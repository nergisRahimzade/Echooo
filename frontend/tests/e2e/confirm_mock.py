"""Drive /confirm (MOCK mode) in Chrome: normal flow, helper fix, double tap, cancel mid-confirm."""
import sys
from playwright.sync_api import sync_playwright, expect

import os
URL = os.environ.get("CONFIRM_URL", "http://localhost:3000/confirm")
STUB = """
window.__spoken = [];
const synth = { speaking:false, cancel(){ window.__spoken.push('[cancel]'); if (this._u) { const u=this._u; this._u=null; u.onerror && u.onerror(); } },
  getVoices(){ return []; },
  speak(u){ window.__spoken.push(u.text); this._u=u; setTimeout(()=>{ if (this._u===u) u.onstart && u.onstart(); }, 50); setTimeout(()=>{ if (this._u===u){ this._u=null; u.onend && u.onend(); } }, 600); } };
Object.defineProperty(window, 'speechSynthesis', { value: synth });
window.SpeechSynthesisUtterance = function(t){ this.text=t; };
"""

def record(page, scope=None):
    btn = (scope or page).get_by_test_id("record-button")
    btn.click(); page.wait_for_timeout(900); btn.click()

def spoken(page):
    return [s for s in page.evaluate("window.__spoken") if s != "[cancel]"]

with sync_playwright() as p:
    b = p.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
    ctx = b.new_context(permissions=["microphone"], viewport={"width": 420, "height": 900})
    ctx.add_init_script(STUB)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(URL)
    expect(page.get_by_test_id("mock-badge")).to_be_visible()

    # 1. normal flow
    record(page)
    expect(page.get_by_test_id("candidate-sentence")).to_have_text("I do not want coffee", timeout=5000)
    expect(page.get_by_test_id("provenance")).to_contain_text("Not approved yet")
    page.wait_for_timeout(300)
    assert spoken(page) == ["I do not want coffee"], spoken(page)  # auto private preview
    page.screenshot(path="/tmp/1-review.png")
    page.get_by_test_id("confirm").click()
    page.get_by_test_id("confirm").click(force=True)  # double tap while confirming
    expect(page.get_by_test_id("playing-marker")).to_contain_text("Playing out loud", timeout=5000)
    page.screenshot(path="/tmp/2-playing.png")
    expect(page.get_by_test_id("provenance")).to_contain_text("Approved by you", timeout=5000)
    page.wait_for_timeout(800)
    assert spoken(page) == ["I do not want coffee", "I do not want coffee"], spoken(page)  # preview + one playback

    # 2. new sentence, helper fix, confirm
    record(page)
    expect(page.get_by_test_id("candidate-sentence")).to_have_text("Can you open the window", timeout=5000)
    page.get_by_test_id("fix").click()
    page.get_by_role("radio", name="A helper types").click()
    page.get_by_test_id("fix-text").fill("Can you close the window")
    page.get_by_test_id("fix-submit").click()
    expect(page.get_by_test_id("candidate-sentence")).to_have_text("Can you close the window", timeout=5000)
    expect(page.get_by_test_id("provenance")).to_contain_text("Version 2")
    expect(page.get_by_test_id("provenance")).to_contain_text("Edited by a helper")
    expect(page.get_by_test_id("provenance")).to_contain_text("Not approved yet")
    page.screenshot(path="/tmp/3-helper-fix.png")
    before = len(spoken(page))
    page.get_by_test_id("confirm").click()
    expect(page.get_by_test_id("provenance")).to_contain_text("Approved by you", timeout=5000)
    page.wait_for_timeout(1000)
    assert spoken(page)[-1] == "Can you close the window", spoken(page)
    assert "Can you open the window" not in spoken(page)[before:], spoken(page)

    # 3. cancel while confirm is pending: nothing plays
    record(page)
    expect(page.get_by_test_id("candidate-sentence")).to_have_text("I need a break", timeout=5000)
    page.wait_for_timeout(700)
    before = len(spoken(page))
    page.get_by_test_id("confirm").click()
    page.get_by_test_id("cancel").click()
    expect(page.get_by_test_id("cancelled")).to_be_visible(timeout=5000)
    page.wait_for_timeout(1500)
    assert len(spoken(page)) == before, spoken(page)
    page.screenshot(path="/tmp/4-cancelled.png")

    # 4. Fix pressed while Confirm is pending: the old version must not play
    record(page)
    expect(page.get_by_test_id("candidate-sentence")).to_have_text("I do not want coffee", timeout=5000)
    page.wait_for_timeout(700)
    before = len(spoken(page))
    page.get_by_test_id("confirm").click()
    page.get_by_test_id("fix").click()
    expect(page.get_by_test_id("fix-panel")).to_be_visible()
    page.wait_for_timeout(1500)
    assert len(spoken(page)) == before, spoken(page)
    expect(page.get_by_test_id("playing-marker")).to_have_count(0)
    page.get_by_test_id("fix-back").click()
    expect(page.get_by_test_id("provenance")).to_contain_text("Not approved yet")

    assert not errors, errors
    print("E2E OK. spoken:", spoken(page))
    b.close()
