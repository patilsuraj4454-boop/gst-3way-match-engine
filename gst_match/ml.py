"""Local machine-learning helpers for invoice risk scoring.

Two small standard-library models, trained in-process:

* Logistic regression over reconciliation features (rate/qty/total
  deviations, issue counts, round amounts, duplicate signals) that
  estimates the probability an invoice is anomalous / fraudulent.
* TF-IDF cosine similarity between invoice descriptions, combined
  with amount and vendor closeness, to flag likely duplicates even
  when the invoice number differs.

Scores are decision support only; the deterministic 3-way match in
:mod:`gst_match.engine` remains the source of truth for payment.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

_TOKEN = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall(str(text or "").lower())


# ---------------------------------------------------------------- TF-IDF


class TfidfIndex:
    def __init__(self, documents: list[str]) -> None:
        tokenised = [tokenize(doc) for doc in documents]
        doc_freq: Counter[str] = Counter()
        for tokens in tokenised:
            doc_freq.update(set(tokens))
        total = max(len(documents), 1)
        self.idf = {
            term: math.log((1 + total) / (1 + freq)) + 1.0
            for term, freq in doc_freq.items()
        }

    def vector_for(self, text: str) -> dict[str, float]:
        tokens = tokenize(text)
        if not tokens:
            return {}
        counts = Counter(tokens)
        vector = {
            term: (count / len(tokens)) * self.idf.get(term, 1.0)
            for term, count in counts.items()
        }
        norm = math.sqrt(sum(v * v for v in vector.values()))
        return {t: v / norm for t, v in vector.items()} if norm else {}

    @staticmethod
    def cosine(left: dict[str, float], right: dict[str, float]) -> float:
        if not left or not right:
            return 0.0
        smaller, larger = (left, right) if len(left) <= len(right) else (right, left)
        return sum(v * larger.get(t, 0.0) for t, v in smaller.items())


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return default


def _invoice_text(invoice: dict[str, Any]) -> str:
    parts = [
        str(invoice.get("vendor", "")),
        str(invoice.get("description", "")),
    ]
    for line in invoice.get("lines") or invoice.get("items") or []:
        if isinstance(line, dict):
            parts.append(str(line.get("description", "")))
            parts.append(str(line.get("sku", "")))
            parts.append(str(line.get("hsn", "")))
    return " ".join(parts)


def _invoice_amount(invoice: dict[str, Any]) -> float:
    for key in ("total", "amount", "grand_total", "invoice_total"):
        if invoice.get(key) is not None:
            return _num(invoice[key])
    total = 0.0
    for line in invoice.get("lines") or invoice.get("items") or []:
        if isinstance(line, dict):
            total += _num(line.get("total")) or (
                _num(line.get("qty", line.get("quantity"))) * _num(line.get("rate", line.get("price")))
            )
    return total


def duplicate_similarity(
    invoice: dict[str, Any],
    history: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Score how similar an invoice is to previously seen invoices."""
    history = [h for h in (history or []) if isinstance(h, dict)]
    if not history:
        return {"max_similarity": 0.0, "likely_duplicate": False, "matches": []}
    index = TfidfIndex([_invoice_text(invoice)] + [_invoice_text(h) for h in history])
    target_vector = index.vector_for(_invoice_text(invoice))
    target_amount = _invoice_amount(invoice)
    target_vendor = str(invoice.get("vendor", "")).strip().lower()

    matches = []
    for past in history:
        text_similarity = index.cosine(target_vector, index.vector_for(_invoice_text(past)))
        past_amount = _invoice_amount(past)
        if target_amount and past_amount:
            amount_closeness = 1.0 - min(
                abs(target_amount - past_amount) / max(target_amount, past_amount), 1.0
            )
        else:
            amount_closeness = 0.0
        same_vendor = bool(
            target_vendor
            and target_vendor == str(past.get("vendor", "")).strip().lower()
        )
        same_number = bool(
            invoice.get("invoice_no")
            and invoice.get("invoice_no") == past.get("invoice_no", past.get("number"))
        )
        similarity = (
            0.45 * text_similarity
            + 0.35 * amount_closeness
            + 0.1 * (1.0 if same_vendor else 0.0)
            + 0.1 * (1.0 if same_number else 0.0)
        )
        matches.append(
            {
                "invoice_no": past.get("invoice_no", past.get("number")),
                "vendor": past.get("vendor"),
                "amount": past_amount,
                "text_similarity": round(text_similarity, 4),
                "amount_closeness": round(amount_closeness, 4),
                "same_vendor": same_vendor,
                "same_number": same_number,
                "similarity": round(similarity, 4),
            }
        )
    matches.sort(key=lambda item: item["similarity"], reverse=True)
    best = matches[0]["similarity"] if matches else 0.0
    return {
        "max_similarity": best,
        "likely_duplicate": best >= 0.8,
        "matches": matches[:5],
    }


# ------------------------------------------------------- anomaly model


def _robust_z(value: float, history_values: list[float]) -> float:
    """Median/MAD z-score; 0 when there is no usable history."""
    values = sorted(v for v in history_values if v)
    if len(values) < 3 or not value:
        return 0.0
    median = values[len(values) // 2]
    deviations = sorted(abs(v - median) for v in values)
    mad = deviations[len(deviations) // 2] or (abs(median) * 0.1) or 1.0
    return min(abs(value - median) / (1.4826 * mad), 10.0)


def extract_features(
    result: dict[str, Any],
    invoice: dict[str, Any] | None = None,
    history: list[dict[str, Any]] | None = None,
    duplicate_score: float = 0.0,
) -> tuple[list[float], dict[str, float]]:
    """Feature vector + named values from a reconcile() result."""
    invoice = invoice if isinstance(invoice, dict) else {}
    history = history or []
    lines = result.get("lines") or []
    issues = result.get("issues") or []

    rate_deviation = 0.0
    qty_deviation = 0.0
    for line in lines:
        rate_po, rate_inv = _num(line.get("rate_po")), _num(line.get("rate_invoice"))
        if rate_po:
            rate_deviation = max(rate_deviation, abs(rate_inv - rate_po) / rate_po)
        received, invoiced = _num(line.get("qty_received")), _num(line.get("qty_invoiced"))
        if received:
            qty_deviation = max(qty_deviation, abs(invoiced - received) / received)

    computed = result.get("computed") or {}
    total = _num(computed.get("total")) or _invoice_amount(invoice)
    round_amount = 1.0 if total and total % 1000 == 0 else 0.0
    amount_z = _robust_z(total, [_invoice_amount(h) for h in history if isinstance(h, dict)])
    error_issues = sum(1 for i in issues if i.get("severity") == "error")
    warning_issues = sum(1 for i in issues if i.get("severity") == "warning")
    codes = " ".join(str(i.get("code", "")) for i in issues).lower()

    named = {
        "rate_deviation": round(min(rate_deviation, 2.0), 4),
        "qty_deviation": round(min(qty_deviation, 2.0), 4),
        "error_issues": float(error_issues),
        "warning_issues": float(warning_issues),
        "duplicate_similarity": round(duplicate_score, 4),
        "amount_z_score": round(amount_z, 4),
        "round_amount": round_amount,
        "gst_mismatch": 1.0 if "gst" in codes or "hsn" in codes else 0.0,
        "status_exception": 1.0 if result.get("status") == "EXCEPTION" else 0.0,
    }
    vector = [
        min(rate_deviation, 2.0),
        min(qty_deviation, 2.0),
        min(error_issues, 5) / 5,
        min(warning_issues, 5) / 5,
        duplicate_score,
        min(amount_z, 5.0) / 5,
        round_amount,
        named["gst_mismatch"],
        named["status_exception"],
    ]
    return vector, named


# (features, anomalous) -- clean matches vs typical fraud/error shapes.
_TRAINING: list[tuple[list[float], int]] = [
    ([0, 0, 0, 0, 0.1, 0.1, 0, 0, 0], 0), ([0.01, 0, 0, 0.2, 0.2, 0.2, 0, 0, 0], 0),
    ([0, 0.02, 0, 0, 0.3, 0.0, 1, 0, 0], 0), ([0.02, 0.01, 0, 0.2, 0.1, 0.3, 0, 0, 0], 0),
    ([0, 0, 0, 0, 0.0, 0.4, 0, 0, 0], 0), ([0.03, 0, 0.2, 0, 0.2, 0.1, 0, 0, 1], 0),
    ([0.25, 0, 0.4, 0.2, 0.2, 0.3, 0, 0, 1], 1), ([0, 0.3, 0.4, 0, 0.1, 0.2, 0, 0, 1], 1),
    ([0.05, 0.05, 0.2, 0.2, 0.95, 0.1, 0, 0, 1], 1), ([0.5, 0.2, 0.6, 0.4, 0.3, 0.8, 1, 1, 1], 1),
    ([0.1, 0, 0.4, 0, 0.85, 0.6, 1, 0, 1], 1), ([0, 0, 0.2, 0.4, 0.2, 0.9, 1, 1, 1], 1),
    ([0.15, 0.1, 0.2, 0.2, 0.4, 0.5, 0, 1, 1], 1), ([0.02, 0.02, 0, 0.4, 0.5, 0.2, 0, 0, 0], 0),
    ([0.4, 0, 0.2, 0, 0.1, 0.4, 0, 0, 1], 1), ([0, 0.5, 0.6, 0.2, 0.2, 0.3, 0, 0, 1], 1),
    ([0.01, 0.01, 0, 0, 0.6, 0.1, 0, 0, 0], 0), ([0.08, 0.04, 0.2, 0.2, 0.7, 0.7, 1, 0, 1], 1),
    ([0, 0, 0, 0.2, 0.15, 0.15, 0, 0, 0], 0), ([0.2, 0.15, 0.4, 0.4, 0.5, 0.6, 0, 1, 1], 1),
]


class LogisticAnomalyModel:
    def __init__(self, epochs: int = 700, learning_rate: float = 0.4) -> None:
        self.weights = [0.0] * 9
        self.bias = 0.0
        count = len(_TRAINING)
        for _ in range(epochs):
            grad_w = [0.0] * 9
            grad_b = 0.0
            for features, label in _TRAINING:
                error = self.predict_proba(features) - label
                for i, value in enumerate(features):
                    grad_w[i] += error * value
                grad_b += error
            for i in range(9):
                self.weights[i] -= learning_rate * (grad_w[i] / count + 0.01 * self.weights[i])
            self.bias -= learning_rate * grad_b / count

    @staticmethod
    def _sigmoid(value: float) -> float:
        return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, value))))

    def predict_proba(self, features: list[float]) -> float:
        return self._sigmoid(self.bias + sum(w * x for w, x in zip(self.weights, features)))

    def training_accuracy(self) -> float:
        correct = sum(
            1 for f, label in _TRAINING if (self.predict_proba(f) >= 0.5) == bool(label)
        )
        return round(correct / len(_TRAINING), 4)


_MODEL = LogisticAnomalyModel()


def risk_band(probability: float) -> str:
    if probability >= 0.7:
        return "high"
    if probability >= 0.4:
        return "medium"
    return "low"


def score_invoice(
    result: dict[str, Any],
    invoice: dict[str, Any] | None = None,
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Anomaly/fraud probability plus duplicate analysis for an invoice."""
    invoice_dict = invoice if isinstance(invoice, dict) else {}
    # History may arrive as seen invoice numbers only; keep dicts for ML.
    history_dicts = [h for h in (history or []) if isinstance(h, dict)]
    duplicates = duplicate_similarity(invoice_dict, history_dicts)
    vector, named = extract_features(
        result, invoice_dict, history_dicts, duplicates["max_similarity"]
    )
    probability = _MODEL.predict_proba(vector)
    reasons = []
    if named["rate_deviation"] > 0.05:
        reasons.append(f"rate deviation {named['rate_deviation']:.0%} vs PO")
    if named["qty_deviation"] > 0.05:
        reasons.append(f"quantity deviation {named['qty_deviation']:.0%} vs GRN")
    if duplicates["likely_duplicate"]:
        reasons.append("very similar to a previously seen invoice")
    if named["amount_z_score"] > 3:
        reasons.append("amount is an outlier vs invoice history")
    if named["gst_mismatch"]:
        reasons.append("GST/HSN mismatch present")
    if named["error_issues"]:
        reasons.append(f"{int(named['error_issues'])} error issue(s) in match")
    return {
        "anomaly_score": round(probability, 4),
        "risk_band": risk_band(probability),
        "features": named,
        "reasons": reasons,
        "duplicates": duplicates,
        "model": {
            "type": "logistic_regression",
            "training_examples": len(_TRAINING),
            "training_accuracy": _MODEL.training_accuracy(),
        },
    }
