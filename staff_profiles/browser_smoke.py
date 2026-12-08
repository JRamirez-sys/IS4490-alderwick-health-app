"""Exercise the actual Django app in a local Chromium browser with fictional records."""
import os
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
os.environ["DJANGO_SETTINGS_MODULE"]="staff_profiles.settings"
os.environ["ALDERWICK_SYNTHETIC_RECORD_CHAT"]="0"
import django
django.setup()
from django.urls import reverse
from accounts.models import User
from clinic.models import Allergy
from clinic.testing import make_office, make_provider, make_patient, make_user, PASSWORD
from playwright.sync_api import sync_playwright, expect

def main():
    office=make_office(name="Alderwick Demo Clinic")
    provider=make_provider(office=office,first_name="Elena",last_name="Morgan")
    front=make_user(User.Role.FRONT_OFFICE,office=office,first_name="Jordan",last_name="Reed")
    admin=make_user(User.Role.ADMIN,is_staff=True,is_superuser=True)
    engineer=make_user(User.Role.AI_ENGINEER)
    patient=make_patient(provider=provider,primary_office=office,first_name="Michael",last_name="Anderson")
    out=Path("browser-screenshots");out.mkdir(exist_ok=True)
    # Only this isolated browser test substitutes Gemini's external network call.
    # The real view, model dispatch, permissions and confirmation code still run.
    test_server = """
import os
import json
from unittest.mock import patch
os.environ["ALDERWICK_SYNTHETIC_RECORD_CHAT"]="1"
from django.core.management import execute_from_command_line
def fake_gemini(prompt, **kwargs):
    data=json.loads(prompt)
    command=data["request"]
    if command=="i need to add an allergy to a patient":
        assert data["selected_patient"] is None
        return json.dumps({"intent":"clarify","answer":"Of course. Which patient should I look up?"})
    if command=="Michael Anderson":
        assert data["selected_patient"] is not None
        assert any(m["content"]=="i need to add an allergy to a patient" for m in data["conversation"])
        return json.dumps({"intent":"clarify","answer":"What allergy and reaction should I document?"})
    plans={
        "Add a mild latex allergy with rash": {"action":"allergy","record_id":None,"payload":{"substance":"latex","severity":"mild","reaction":"rash"}},
        "Update phone number to 555-0199": {"action":"patient.edit","record_id":None,"payload":{"phone":"555-0199"}},
    }
    if command not in plans:
        raise AssertionError("Unexpected browser test model request")
    return json.dumps({"intent":"propose","actions":[plans[command]]})
with patch("clinic.gemini.generate_text",side_effect=fake_gemini):
    execute_from_command_line(["manage.py","runserver","127.0.0.1:8123","--noreload","--settings=staff_profiles.settings"])
"""
    server=subprocess.Popen([sys.executable,"-c",test_server],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    base="http://127.0.0.1:8123"
    def allergy_exists():
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(lambda: Allergy.objects.filter(patient_id=patient.pk,substance="latex").exists()).result()
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(base+"/accounts/login/",timeout=2).close()
                break
            except OSError:time.sleep(0.5)
        else:raise RuntimeError("Django server did not start")
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True)
            def login(user):
                context=browser.new_context(viewport={"width":1440,"height":1000},device_scale_factor=1)
                page=context.new_page()
                page.goto(base+"/accounts/login/")
                page.locator('input[name="username"]').fill(user.username)
                page.locator('input[name="password"]').fill(PASSWORD)
                page.locator('form button[type="submit"]').click()
                page.wait_for_url(lambda url:"/accounts/login/" not in url)
                return context,page
            def chat(page,text):
                page.locator("[data-assistant-input]").fill(text)
                with page.expect_response(lambda r:"/staff/assistant/chat/" in r.url) as info:
                    page.locator("[data-assistant-submit]").click()
                response=info.value
                expect(page.locator("[data-assistant-submit]")).to_be_enabled()
                return response
            context,page=login(provider.user)
            page.goto(base+"/staff/clinician/")
            page.get_by_role("button",name="Open Employee assistant").click()
            panel=page.locator(".staff-assistant-panel")
            for width,height in [(1440,1000),(1280,720),(390,844)]:
                page.set_viewport_size({"width":width,"height":height})
                expect(panel).to_be_visible()
                sizes=panel.evaluate("""el => {
                    const r=el.getBoundingClientRect(), t=el.querySelector('[data-assistant-messages]').getBoundingClientRect(), s=el.querySelector('[data-assistant-submit]').getBoundingClientRect();
                    return {top:r.top,bottom:r.bottom,left:r.left,right:r.right,transcript:t.height,sendBottom:s.bottom,sendTop:s.top};
                }""")
                assert sizes["top"]>=0 and sizes["bottom"]<=height and sizes["left"]>=0 and sizes["right"]<=width, sizes
                assert sizes["transcript"]>=100, sizes
                assert sizes["sendBottom"]<=sizes["bottom"]+1 and sizes["sendTop"]>=sizes["top"], sizes
                panel.locator("[data-assistant-new-chat]").click()
                expect(panel.get_by_text("How can I help? Tell me what you would like to do.")).to_be_visible()
                page.screenshot(path=str(out/f"floating-assistant-{width}x{height}.png"),full_page=True)
            page.set_viewport_size({"width":1440,"height":1000})
            page.goto(base+"/staff/assistant/")
            page.locator("[data-assistant-mode]").select_option("records")
            first=chat(page,"i need to add an allergy to a patient")
            assert first.ok and first.json()["response_engine"]=="gemini"
            expect(page.get_by_text("Of course. Which patient should I look up?",exact=True)).to_be_visible()
            second=chat(page,"Michael Anderson")
            assert second.ok and second.json()["response_engine"]=="gemini"
            expect(page.get_by_text("What allergy and reaction should I document?",exact=True)).to_be_visible()
            response=chat(page,"Add a mild latex allergy with rash")
            assert response.ok and response.json()["response_engine"]=="gemini"
            expect(page.get_by_text("Nothing has changed.",exact=False)).to_be_visible()
            assert not allergy_exists()
            page.screenshot(path=str(out/"01-doctor-chat.png"),full_page=True)
            page.get_by_role("link",name="Review and confirm allergy",exact=False).click()
            expect(page.get_by_role("heading",name="Confirm proposed change")).to_be_visible()
            page.screenshot(path=str(out/"02-clinical-confirmation.png"),full_page=True)
            page.get_by_role("button",name="Confirm change").click()
            page.wait_for_url("**/staff/profiles/patient/**")
            assert allergy_exists()
            context.close()
            context,page=login(front)
            page.goto(base+"/staff/assistant/")
            page.locator("[data-assistant-mode]").select_option("records")
            assert chat(page,"Open Michael Anderson").ok
            response=chat(page,"Update phone number to 555-0199")
            assert response.ok and response.json()["response_engine"]=="gemini"
            page.screenshot(path=str(out/"03-front-desk-chat.png"),full_page=True)
            page.get_by_role("link",name="Review and confirm patient edit",exact=False).click()
            page.screenshot(path=str(out/"04-administrative-confirmation.png"),full_page=True)
            page.get_by_role("button",name="Confirm change").click()
            page.wait_for_url("**/staff/profiles/patient/**")
            context.close()
            context,page=login(patient.user)
            page.goto(base+"/portal/health-record/")
            expect(page.get_by_text("latex",exact=False).first).to_be_visible()
            page.screenshot(path=str(out/"05-patient-portal-health-record.png"),full_page=True)
            page.goto(base+"/portal/profile/")
            expect(page.get_by_text("555-0199",exact=True)).to_be_visible()
            page.screenshot(path=str(out/"06-patient-portal-profile.png"),full_page=True)
            context.close()
            context,page=login(admin)
            response=page.goto(base+reverse("staff_profiles:dashboard"))
            assert response.status==200
            expect(page.get_by_role("heading",name="Superadmin workspace")).to_be_visible()
            expect(page.get_by_role("heading",name="Patient directory")).to_be_visible()
            expect(page.get_by_text("Michael Anderson",exact=True)).to_be_visible()
            page.screenshot(path=str(out/"07-superadmin-workspace.png"),full_page=True)
            page.get_by_role("row").filter(has_text="Michael Anderson").get_by_role("link",name="View profile").click()
            expect(page).to_have_url(base+reverse("staff_profiles:patient",args=[patient.pk]))
            expect(page.get_by_text("Michael Anderson",exact=False).first).to_be_visible()
            page.screenshot(path=str(out/"08-superadmin-profile.png"),full_page=True)
            context.close()
            context,page=login(engineer)
            response=page.goto(base+reverse("aiops:index"))
            assert response.status==200
            expect(page.get_by_role("heading",name="AI operations dashboard")).to_be_visible()
            page.screenshot(path=str(out/"09-ai-operations.png"),full_page=True)
            response=page.goto(base+reverse("staff_profiles:dashboard"))
            assert response.status==200
            expect(page.get_by_role("heading",name="AI engineer workspace")).to_be_visible()
            expect(page.get_by_role("heading",name="Platform overview")).to_be_visible()
            expect(page.get_by_role("heading",name="Patient directory")).to_have_count(0)
            expect(page.get_by_text("Michael Anderson",exact=False)).to_have_count(0)
            page.screenshot(path=str(out/"10-ai-engineer-workspace.png"),full_page=True)
            response=page.goto(base+reverse("staff_profiles:patient",args=[patient.pk]))
            assert response.status==403
            expect(page.get_by_text("Michael Anderson",exact=False)).to_have_count(0)
            context.close()
            # Scenic UI acceptance: actual public, patient, clinical, front-office, admin and engineer pages.
            public_context=browser.new_context(viewport={"width":1440,"height":1000})
            public_page=public_context.new_page()
            assert public_page.goto(base+"/").status==200
            expect(public_page.locator(".site-footer")).to_be_visible()
            assert public_page.locator(".site-footer").evaluate("(el) => getComputedStyle(el).backgroundImage.includes('alderwick-red-rock.svg')")
            public_page.screenshot(path=str(out/"11-scenic-public.png"),full_page=True)
            public_context.close()
            for role_user, route, shot in [
                (provider.user, reverse("staff_profiles:patient",args=[patient.pk]), "12-scenic-doctor-profile.png"),
                (front, reverse("staff_profiles:patient",args=[patient.pk]), "13-scenic-front-office.png"),
                (patient.user, reverse("portal:dashboard"), "14-scenic-patient.png"),
                (admin, reverse("admin:index"), "15-scenic-administration.png"),
                (engineer, reverse("aiops:index"), "16-scenic-engineer.png"),
            ]:
                context,page=login(role_user)
                assert page.goto(base+route).status==200
                if role_user.role in (User.Role.DOCTOR,User.Role.FRONT_OFFICE):
                    expect(page.locator(".profile-split")).to_be_visible()
                    expect(page.locator(".profile-side [data-assistant-input]")).to_be_visible()
                    assert page.locator("[data-assistant-form]").count()==1
                    assert page.locator(".profile-split").evaluate("(el) => getComputedStyle(el).gridTemplateColumns.split(' ').length")==2
                    if role_user.role==User.Role.FRONT_OFFICE:
                        expect(page.locator(".record-allergies")).to_have_count(0)
                        expect(page.locator(".record-medications")).to_have_count(0)
                        expect(page.locator(".record-labs")).to_have_count(0)
                    page.screenshot(path=str(out/shot),full_page=True)
                    page.set_viewport_size({"width":390,"height":844})
                    assert page.locator(".profile-split").evaluate("(el) => getComputedStyle(el).gridTemplateColumns.split(' ').length")==1
                    page.screenshot(path=str(out/("mobile-"+shot)),full_page=True)
                elif role_user.role==User.Role.ADMIN:
                    expect(page.locator("#site-name")).to_be_visible()
                    assert page.locator("#container").evaluate("(el) => getComputedStyle(el).backgroundImage.includes('alderwick-red-rock.svg')")
                    page.screenshot(path=str(out/shot),full_page=True)
                else:
                    expect(page.locator("link[href*='alderwick-scenic.css']")).to_have_count(1)
                    page.screenshot(path=str(out/shot),full_page=True)
                context.close()
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)

if __name__=="__main__":main()
