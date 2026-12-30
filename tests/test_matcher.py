import unittest,sys,os
sys.path.insert(0,os.path.dirname(os.path.dirname(__file__)))
from matcher import reconcile,parse_text
class T(unittest.TestCase):
 def test_exceptions(self):
  r=reconcile("samples/po.json","samples/grn.json","samples/invoice.json",{("Acme","INV-9")})
  codes={i["code"] for i in r["issues"]}
  self.assertTrue({"QTY_EXCEEDS_GRN","RATE_OVERCHARGE","HSN_MISMATCH","DUPLICATE_INVOICE"}<=codes)
 def test_clean_text_invoice(self):
  r=reconcile("samples/po.json","samples/grn.json","samples/invoice.txt")
  self.assertEqual(r["status"],"MATCH");self.assertEqual(r["computed"]["total"],53100.0)
 def test_parse(self):self.assertEqual(parse_text("qty: 5")["qty"],5.0)
if __name__=="__main__":unittest.main()
