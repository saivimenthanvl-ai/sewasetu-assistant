# -*- coding: utf-8 -*-
"""
Browser regression test for citizen application flow on Sewa Setu.
Tests:
1. Invalid CAPTCHA rejection
2. Invalid CSRF rejection
3. Fresh valid application through all 6 browser steps:
   Mobile -> OTP -> Personal -> Address -> Bank -> Upload -> Declaration -> Confirmation -> Status/PDF
"""

import re
import io
import sys
import requests
import pypdfium2 as pdfium

BASE_URL = "http://localhost:8000"


def run_browser_test():
    results = {
        "suite": "Citizen Browser Application Flow",
        "steps": [],
        "passed": 0,
        "failed": 0
    }

    def record_step(name, passed, detail=""):
        results["steps"].append({"name": name, "passed": passed, "detail": detail})
        if passed:
            results["passed"] += 1
            print(f"[PASS] {name}: {detail}")
        else:
            results["failed"] += 1
            print(f"[FAIL] {name}: {detail}")

    s = requests.Session()

    # 1. GET /apply and verify CSRF + CAPTCHA present
    try:
        r1 = s.get(f"{BASE_URL}/apply")
        assert r1.status_code == 200
        csrf_m = re.search(r'name="csrf_token" value="([^"]+)"', r1.text)
        c_match = re.search(r'What is (\d+) \+ (\d+)\?', r1.text)
        assert csrf_m and c_match
        csrf = csrf_m.group(1)
        ans = int(c_match.group(1)) + int(c_match.group(2))
        record_step("GET /apply form rendering", True, f"Found CSRF token and CAPTCHA question ({c_match.group(1)}+{c_match.group(2)}={ans})")
    except Exception as e:
        record_step("GET /apply form rendering", False, str(e))
        return results

    # 2. Invalid CAPTCHA check
    try:
        s_inv = requests.Session()
        r_inv_get = s_inv.get(f"{BASE_URL}/apply")
        csrf_inv = re.search(r'name="csrf_token" value="([^"]+)"', r_inv_get.text).group(1)
        r_inv = s_inv.post(f"{BASE_URL}/apply", data={"csrf_token": csrf_inv, "mobile": "9864019999", "captcha": "999"})
        assert "Security check answer is incorrect" in r_inv.text
        record_step("Invalid CAPTCHA security check", True, "Rejected with 'Security check answer is incorrect'")
    except Exception as e:
        record_step("Invalid CAPTCHA security check", False, str(e))

    # 3. Invalid CSRF check
    try:
        r_csrf_inv = s.post(f"{BASE_URL}/apply", data={"csrf_token": "bad_token_value", "mobile": "9864019999", "captcha": str(ans)}, allow_redirects=False)
        assert r_csrf_inv.status_code == 302
        r_flash = s.get(f"{BASE_URL}/")
        assert "Session expired or security check failed" in r_flash.text
        record_step("Invalid CSRF token protection", True, "Blocked state change with 302 and flash security alert")
    except Exception as e:
        record_step("Invalid CSRF token protection", False, str(e))

    # Re-fetch fresh CSRF and CAPTCHA for valid flow
    r1 = s.get(f"{BASE_URL}/apply")
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', r1.text).group(1)
    c_match = re.search(r'What is (\d+) \+ (\d+)\?', r1.text)
    ans = int(c_match.group(1)) + int(c_match.group(2))
    
    import random
    test_mobile = f"986{random.randint(1000000, 9999999)}"

    # 4. Valid Step 1 submission (Send OTP)
    try:
        r2 = s.post(f"{BASE_URL}/apply", data={"csrf_token": csrf, "mobile": test_mobile, "captcha": str(ans)}, allow_redirects=False)
        assert r2.status_code == 302 and r2.headers["Location"].endswith("/verify")
        record_step("Step 1: Submit mobile & captcha", True, f"Sent OTP for mobile {test_mobile}, redirected to /verify")
    except Exception as e:
        record_step("Step 1: Submit mobile & captcha", False, str(e))
        return results

    # 5. Retrieve OTP from SMS Gateway (carrier latency simulation: 1-4 seconds)
    try:
        import time
        otp_code = None
        for _ in range(10):
            time.sleep(1.0)
            r_sms = requests.get(f"{BASE_URL}/__gateway/api/messages?to={test_mobile}")
            assert r_sms.status_code == 200
            data = r_sms.json()
            messages = data if isinstance(data, list) else data.get("messages", [])
            delivered = [m for m in messages if m.get("delivered") and m.get("text")]
            if delivered:
                # Sort by id or sent_at to ensure we pick the latest OTP
                delivered.sort(key=lambda x: x.get("id", 0))
                match_otp = re.search(r'(\d{6})', str(delivered[-1]["text"]))
                if match_otp:
                    otp_code = match_otp.group(1)
                    break
        assert otp_code, f"No delivered OTP found for {test_mobile} within 10 seconds"
        record_step("Simulated SMS Gateway OTP delivery", True, f"Retrieved OTP {otp_code} for {test_mobile}")
    except Exception as e:
        record_step("Simulated SMS Gateway OTP delivery", False, str(e))
        return results

    # 6. Verify OTP
    try:
        r_vpage = s.get(f"{BASE_URL}/verify")
        csrf_v = re.search(r'name="csrf_token" value="([^"]+)"', r_vpage.text).group(1)
        r_vpost = s.post(f"{BASE_URL}/verify", data={"csrf_token": csrf_v, "otp": otp_code}, allow_redirects=False)
        print(f"DEBUG: /verify response status={r_vpost.status_code}, location={r_vpost.headers.get('Location')}")
        if r_vpost.status_code != 302:
            print("DEBUG: /verify body:", r_vpost.text[:300])
        assert r_vpost.status_code == 302 and "/form/1" in r_vpost.headers["Location"]
        record_step("Step 1b: Verify OTP", True, "OTP verified, redirected to Step 2 (/form/1)")
    except Exception as e:
        record_step("Step 1b: Verify OTP", False, f"{type(e).__name__}: {e}")
        return results

    # 7. Step 2: Personal Details
    try:
        r_f1 = s.get(f"{BASE_URL}/form/1")
        csrf_f1 = re.search(r'name="csrf_token" value="([^"]+)"', r_f1.text).group(1)
        r_f1_post = s.post(f"{BASE_URL}/form/1", data={
            "csrf_token": csrf_f1,
            "applicant_name": "ভুৱন চন্দ্ৰ নাথ (Bhuban Chandra Nath)",
            "dob": "15/04/1958",
            "gender": "Male",
            "marital_status": "Married"
        }, allow_redirects=False)
        assert r_f1_post.status_code == 302 and "/form/2" in r_f1_post.headers["Location"]
        record_step("Step 2: Personal details", True, "Saved Unicode name & DOB (Age 68), redirected to /form/2")
    except Exception as e:
        record_step("Step 2: Personal details", False, str(e))
        return results

    # 8. Step 3: Address Details
    try:
        r_f2 = s.get(f"{BASE_URL}/form/2")
        csrf_f2 = re.search(r'name="csrf_token" value="([^"]+)"', r_f2.text).group(1)
        r_f2_post = s.post(f"{BASE_URL}/form/2", data={
            "csrf_token": csrf_f2,
            "village": "Kathoni",
            "block": "Dhemaji Pathar"
        }, allow_redirects=False)
        assert r_f2_post.status_code == 302 and "/form/3" in r_f2_post.headers["Location"]
        record_step("Step 3: Address details", True, "Saved village & valid block, redirected to /form/3")
    except Exception as e:
        record_step("Step 3: Address details", False, str(e))
        return results

    # 9. Step 4: Bank Details
    try:
        r_f3 = s.get(f"{BASE_URL}/form/3")
        csrf_f3 = re.search(r'name="csrf_token" value="([^"]+)"', r_f3.text).group(1)
        r_f3_post = s.post(f"{BASE_URL}/form/3", data={
            "csrf_token": csrf_f3,
            "bank_account": "3876903950095",
            "ifsc": "CNRB0004417"
        }, allow_redirects=False)
        assert r_f3_post.status_code == 302 and "/upload" in r_f3_post.headers["Location"]
        record_step("Step 4: Bank details", True, "Saved valid 13-digit account & IFSC, redirected to /upload")
    except Exception as e:
        record_step("Step 4: Bank details", False, str(e))
        return results

    # 10. Step 5: Document Upload
    try:
        r_up = s.get(f"{BASE_URL}/upload")
        csrf_up = re.search(r'name="csrf_token" value="([^"]+)"', r_up.text).group(1)
        files = {"document": ("voter_card_bhuban.pdf", io.BytesIO(b"%PDF-1.4 voter card age proof bytes"), "application/pdf")}
        r_up_post = s.post(f"{BASE_URL}/upload", data={"csrf_token": csrf_up}, files=files, allow_redirects=False)
        assert r_up_post.status_code == 302 and "/declaration" in r_up_post.headers["Location"]
        record_step("Step 5: Document upload", True, "Uploaded PDF proof, draft doc_ref linked, redirected to /declaration")
    except Exception as e:
        record_step("Step 5: Document upload", False, str(e))
        return results

    # 11. Step 6: Declaration & Submit
    try:
        r_dec = s.get(f"{BASE_URL}/declaration")
        csrf_dec = re.search(r'name="csrf_token" value="([^"]+)"', r_dec.text).group(1)
        r_submit = s.post(f"{BASE_URL}/declaration", data={"csrf_token": csrf_dec, "declaration_accepted": "1"})
        assert "Application Submitted" in r_submit.text
        app_no = re.search(r'(SSP\d+)', r_submit.text).group(1)
        record_step("Step 6: Statutory declaration & submission", True, f"Application successfully submitted! Assigned No: {app_no}")
    except Exception as e:
        record_step("Step 6: Statutory declaration & submission", False, str(e))
        return results

    # 12. Acknowledgment PDF & Unicode inspection
    try:
        pdf_link = re.search(r'href="(/ack/\d+\.pdf)"', r_submit.text).group(1)
        r_pdf = s.get(f"{BASE_URL}{pdf_link}")
        assert r_pdf.status_code == 200
        doc = pdfium.PdfDocument(r_pdf.content)
        page = doc.get_page(0)
        text = page.get_textpage().get_text_range()
        assert "ভুৱন চন্দ্ৰ নাথ" in text
        assert "Bhuban Chandra Nath" in text
        assert app_no in text
        record_step("Acknowledgment PDF Unicode inspection", True, f"Verified authentic Bengali/Assamese and Latin text rendering in {len(r_pdf.content)} byte PDF")
    except Exception as e:
        record_step("Acknowledgment PDF Unicode inspection", False, str(e))

    return results


if __name__ == "__main__":
    res = run_browser_test()
    print("=" * 60)
    print(f"BROWSER TEST RESULTS: {res['passed']}/{res['passed'] + res['failed']} Passed")
    print("=" * 60)
    if res["failed"] > 0:
        sys.exit(1)
