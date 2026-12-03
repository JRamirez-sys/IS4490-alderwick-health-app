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
    server=subprocess.Popen([sys.executable,"manage.py","runserver","127.0.0.1:8123","--noreload","--settings=staff_profiles.settings"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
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
            page.goto(base+"/staff/assistant/")
            page.locator("[data-assistant-mode]").select_option("records")
            assert chat(page,"Open Michael Anderson").ok
            assert chat(page,"Add a mild latex allergy with rash").ok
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
            assert chat(page,"Update phone number to 555-0199").ok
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
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)

if __name__=="__main__":main()
