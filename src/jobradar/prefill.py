"""Optional: open a job in your own browser profile and fill in contact fields. Never submits.

There is deliberately no click, key press or submit call in this file.
"""

from .config import Settings
from .models import is_linkedin

FIELDS = {
    "first_name": r"^\s*(first|given) name",
    "last_name": r"^\s*(last|family) name|surname",
    "name": r"^\s*(full )?name\s*\*?\s*$",
    "email": r"e-?mail",
    "phone": r"phone|mobile",
}


def prefill(settings: Settings, url: str) -> None:
    import re

    if not settings.flag("ENABLE_BROWSER_PREFILL"):
        raise PermissionError("Off by default. Set ENABLE_BROWSER_PREFILL=true in .env to use it.")
    if is_linkedin(url):
        raise PermissionError("LinkedIn pages are never automated. Open the link yourself.")
    profile = settings.env("BROWSER_PROFILE_DIR")
    if not profile:
        raise PermissionError("Set BROWSER_PROFILE_DIR in .env to the browser profile folder to use.")
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as exc:
        raise PermissionError("Run: pip install 'job-radar[browser]' && playwright install chromium") from exc

    name = str(settings.config.profile.get("name", ""))
    first, _, last = name.partition(" ")
    values = {
        "first_name": first, "last_name": last, "name": name,
        "email": settings.env("APPLICANT_EMAIL"), "phone": settings.env("APPLICANT_PHONE"),
    }  # fmt: skip
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(profile, headless=False)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_timeout(1500)
            for key, pattern in FIELDS.items():
                box = page.get_by_label(re.compile(pattern, re.I)).first
                try:
                    if values[key] and box.is_visible() and box.is_editable() and not box.input_value():
                        box.fill(values[key])
                        print(f"Filled {key.replace('_', ' ')}")
                except Error:
                    continue
            print("HUMAN CONFIRM REQUIRED: check the form and submit it yourself in the browser.")
            input("Press Enter here when you are done to close the browser. ")
        finally:
            context.close()
