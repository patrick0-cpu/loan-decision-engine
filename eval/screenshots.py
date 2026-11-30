"""Dashboard screenshots for the README (Part E), on a database copy.

    python eval/screenshots.py

Starts Streamlit on a spare port with a copy of loans.db, then with Playwright and the installed
Chrome: the login page (password hidden, then visible with a placeholder text typed, never a real
password), signs in as the administrator (password read from .env, typed into the hidden field),
Home with the logo, and the chat panel dragged to two widths. Also renders every page once signed in and
reports any page error. Images go to docs/.
"""
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = str(ROOT / ".venv" / "Scripts" / "python.exe") if os.name == "nt" else sys.executable
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
PAGES = ["", "Portfolio_overview", "Model", "Score_an_applicant", "Officer_review_queue", "Audit_log", "Operations"]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    from dotenv import dotenv_values
    cfg = dotenv_values(ROOT / ".env")
    real = (cfg.get("DATABASE_URL") or "sqlite:///loans.db").replace("sqlite:///", "")
    real = Path(real) if Path(real).is_absolute() else ROOT / real
    work = Path(tempfile.mkdtemp(prefix="loan_shots_"))
    db = work / "loans.db"
    src = sqlite3.connect(f"file:{real}?mode=ro", uri=True)
    dst = sqlite3.connect(db)
    src.backup(dst)
    dst.close()
    src.close()
    port = free_port()
    env = dict(os.environ, DATABASE_URL=f"sqlite:///{db.as_posix()}", UPLOADS_DIR=str(work / "uploads"),
               STAGING_DIR=str(work / "staging"), INBOX_DIR=str(work / "inbox"), MLFLOW_ENABLED="false",
               RECEIVER_DATABASE_URL=f"sqlite:///{(work / 'receiver.db').as_posix()}")
    st = subprocess.Popen([PY, "-m", "streamlit", "run", str(ROOT / "app" / "Home.py"), "--server.port", str(port),
                           "--server.headless", "true", "--browser.gatherUsageStats", "false"],
                          cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://localhost:{port}"
    report = {}
    try:
        import urllib.request
        for _ in range(120):
            try:
                urllib.request.urlopen(url + "/_stcore/health", timeout=2)
                break
            except OSError:
                time.sleep(1)
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=CHROME if Path(CHROME).exists() else None)
            page = browser.new_page(viewport={"width": 1500, "height": 950})
            page.goto(url)
            page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=120_000)
            time.sleep(2)
            page.screenshot(path=str(ROOT / "docs" / "login-hidden.png"))
            page.get_by_role("textbox", name="Password").fill("example")
            page.get_by_role("button", name="∅", exact=True).click()
            page.get_by_role("button", name="O", exact=True).wait_for(timeout=30_000)
            page.mouse.move(5, 900)
            time.sleep(1.5)
            page.screenshot(path=str(ROOT / "docs" / "login-visible.png"))
            report["login"] = "both states captured"
            page.get_by_role("button", name="O", exact=True).click()
            page.get_by_role("button", name="∅", exact=True).wait_for(timeout=30_000)
            page.get_by_role("textbox", name="User name").fill(cfg.get("ADMIN_USERNAME") or "admin")
            page.get_by_role("textbox", name="Password").fill(cfg.get("ADMIN_PASSWORD") or "")
            page.get_by_role("button", name="Sign in", exact=True).click()
            page.get_by_text("Loan Decision Support").first.wait_for(timeout=120_000)
            time.sleep(4)
            page.screenshot(path=str(ROOT / "docs" / "home-logo.png"))
            widths = {}
            handle = page.locator(".loan-chat-handle").first
            handle.wait_for(timeout=30_000)
            for width, target in (("narrow", 300), ("wide", 620)):
                hb = handle.bounding_box()
                col = page.locator(".loan-chat-col").first.bounding_box()
                x0, y0 = hb["x"] + hb["width"] / 2, hb["y"] + hb["height"] / 2
                page.mouse.move(x0, y0)
                page.mouse.down()
                page.mouse.move(col["x"] + col["width"] - target, y0, steps=12)   # drag the border
                page.mouse.up()
                page.mouse.move(5, 900)
                time.sleep(2)
                page.screenshot(path=str(ROOT / "docs" / f"chat-{width}.png"))
                box = page.locator(".loan-chat-col").first.bounding_box()
                widths[width] = round(box["width"]) if box else None
            report["chat_panel_px"] = widths
            # the width is kept across pages, and every page renders signed in (sidebar links keep the session)
            errors = {}
            labels = {"": "Home", "Portfolio_overview": "Portfolio overview", "Model": "Model",
                      "Score_an_applicant": "Score an applicant", "Officer_review_queue": "Officer review queue",
                      "Audit_log": "Audit log", "Operations": "Operations"}
            for name in PAGES[1:] + [""]:
                page.locator("[data-testid='stSidebarNav'] a").get_by_text(labels[name], exact=True).click()
                time.sleep(8)
                box = page.locator(".loan-chat-col").first.bounding_box()
                active = round(box["width"]) if box else None
                errors[labels[name]] = {"exceptions": page.locator("[data-testid='stException']").count(),
                                        "login_shown": page.get_by_role("button", name="Sign in", exact=True).count(),
                                        "chat_panel_px": active}
            report["pages"] = errors
            browser.close()
    finally:
        st.kill()
    print(report)


if __name__ == "__main__":
    main()
