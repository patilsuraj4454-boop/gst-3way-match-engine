"""Web server: dashboard + JSON API for GST 3-way matching."""
import json, os, logging
logging.basicConfig(level=logging.INFO,format="%(message)s")
log=logging.getLogger(__name__)
MAX_BODY=int(os.environ.get("MAX_BODY_BYTES","1048576"))
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
ROOT=Path(__file__).resolve().parent
def run(handler, port=None):
    port=int(port or os.environ.get("PORT","8000")); host=os.environ.get("HOST","0.0.0.0")
    print(json.dumps({"event":"startup","host":host,"port":port}),flush=True)
    ThreadingHTTPServer((host,port),handler).serve_forever()
class Base(BaseHTTPRequestHandler):
    def log_message(self,fmt,*a): log.info(json.dumps({"event":"request","method":self.command,"path":self.path}))
    def send_json(self,obj,code=200):
        b=json.dumps(obj,default=str).encode(); self.send_response(code)
        self.send_header("Content-Type","application/json"); self.send_header("Content-Length",str(len(b))); self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get("Content-Length") or 0)
        if n<0 or n>MAX_BODY: raise ValueError("request body too large")
        raw=self.rfile.read(n) if n else b"{}"
        data=json.loads(raw or b"{}")
        if not isinstance(data,dict): raise ValueError("JSON object required")
        return data
    def dashboard(self):
        p=ROOT/"dashboard.html"; b=p.read_bytes(); self.send_response(200)
        self.send_header("Content-Type","text/html; charset=utf-8"); self.send_header("Content-Length",str(len(b))); self.end_headers(); self.wfile.write(b)

from gst_match import reconcile, score_invoice
class Handler(Base):
    def do_GET(self):
        if self.path in ("/","/dashboard.html"): return self.dashboard()
        if self.path in ("/health","/api/health"): return self.send_json({"status":"ok","service":"gst-3way-match-engine"})
        if self.path=="/api/sample":
            return self.send_json({"po":json.loads((ROOT/"samples/po.json").read_text()),"grn":json.loads((ROOT/"samples/grn.json").read_text()),"invoice":(ROOT/"samples/invoice.txt").read_text()})
        return self.send_json({"error":"not found"},404)
    def do_POST(self):
        try:
            data=self.body()
            if self.path=="/api/reconcile":
                # po/grn/invoice may each be a JSON object, list (GRNs), JSON string, or key: value text
                invoice=data.get("invoice",data.get("inv"))
                history=data.get("history") or data.get("seen_invoices")
                result=reconcile(data.get("po"),data.get("grn"),invoice,seen_invoices=data.get("seen_invoices"),tolerances=data.get("tolerances"))
                result["ml"]=score_invoice(result,invoice if isinstance(invoice,dict) else {},history)
                return self.send_json(result)
            if self.path=="/api/ml/score":
                invoice=data.get("invoice",data.get("inv"))
                history=data.get("history") or data.get("seen_invoices")
                result=reconcile(data.get("po"),data.get("grn"),invoice,seen_invoices=data.get("seen_invoices"),tolerances=data.get("tolerances"))
                return self.send_json(score_invoice(result,invoice if isinstance(invoice,dict) else {},history))
            return self.send_json({"error":"not found"},404)
        except (ValueError,KeyError,TypeError) as e: return self.send_json({"error":str(e)},400)
        except Exception: log.exception(json.dumps({"event":"error","path":self.path})); return self.send_json({"error":"internal error"},500)
if __name__=="__main__": run(Handler)
