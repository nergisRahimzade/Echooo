"""C2: drive the listener view on /confirm (MOCK mode) in Chromium.

Checks: blocked before approval (no candidate text), helper edit blocked, approved text only while
loading / playing / ended, opening / flipping / closing never starts or restarts audio, cancel clears
it, Escape + focus return + Tab containment, Turkish UI, dark theme, long text on small screens,
reduced motion. MOCK only: proves nothing about the real B4/B5 endpoints.

Run with the dev server up:  CONFIRM_URL=http://localhost:3000/confirm python3 tests/e2e/listener_mock.py
Screenshots go to $SHOTS (default /tmp/listener).
"""
import os
from playwright.sync_api import sync_playwright, expect

URL = os.environ.get("CONFIRM_URL", "http://localhost:3000/confirm")
SHOTS = os.environ.get("SHOTS", "/tmp/listener")
os.makedirs(SHOTS, exist_ok=True)

# Fake speechSynthesis that behaves like a browser: start event, then end after `window.__speakMs`.
STUB = """
window.__spoken = []; window.__speakMs = 2500;
const synth = { speaking:false, cancel(){ window.__spoken.push('[cancel]'); if (this._u) { const u=this._u; this._u=null; u.onerror && u.onerror(); } },
  getVoices(){ return []; },
  speak(u){ window.__spoken.push(u.text); this._u=u;
    setTimeout(()=>{ if (this._u===u) u.onstart && u.onstart(); }, 150);
    setTimeout(()=>{ if (this._u===u){ this._u=null; u.onend && u.onend(); } }, window.__speakMs); } };
Object.defineProperty(window, 'speechSynthesis', { value: synth });
window.SpeechSynthesisUtterance = function(t){ this.text=t; };
"""

LONG_TR = ("Bugün öğleden sonra doktora gitmem gerekiyor, ama otobüs çok kalabalık olduğu için "
           "lütfen beni arabayla götürebilir misin? Çok teşekkür ederim, gerçekten çok önemli.")


def record(page):
    btn = page.get_by_test_id("record-button")
    btn.click(); page.wait_for_timeout(900); btn.click()


def spoken(page):
    return [s for s in page.evaluate("window.__spoken") if s != "[cancel]"]


def open_listener(page):
    page.get_by_test_id("show-listener").click()
    expect(page.get_by_test_id("listener-view")).to_be_visible()


def close_listener(page, how="button"):
    if how == "escape":
        page.keyboard.press("Escape")
    else:
        page.get_by_test_id("close-listener").click()
    expect(page.get_by_test_id("listener-view")).to_have_count(0)


def no_horizontal_overflow(page):
    return page.evaluate("""() => {
      const el = document.querySelector('[data-testid=listener-text]');
      const box = el.getBoundingClientRect();
      return el.scrollWidth <= el.clientWidth + 1 && box.left >= -1 && box.right <= window.innerWidth + 1;
    }""")


def wait_preview_done(page):
    page.wait_for_function("() => !window.speechSynthesis._u", timeout=8000)


def run(p, *, lang="en", theme="light", viewport=(420, 900), reduced=False, tag=""):
    b = p.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
    ctx = b.new_context(permissions=["microphone"], viewport={"width": viewport[0], "height": viewport[1]},
                        reduced_motion="reduce" if reduced else "no-preference",
                        color_scheme="dark" if theme == "dark" else "light")
    ctx.add_init_script(STUB)
    ctx.add_init_script(f"localStorage.setItem('echo.uiLang','{lang}'); localStorage.setItem('echo.theme','{theme}');")
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(URL)
    return b, page, errors


with sync_playwright() as p:
    # ---------- 1. English, light: the safety flow ----------
    b, page, errors = run(p)
    record(page)
    expect(page.get_by_test_id("candidate-sentence")).to_have_text("I do not want coffee", timeout=5000)
    wait_preview_done(page)
    n = len(spoken(page))

    open_listener(page)
    view = page.get_by_test_id("listener-view")
    expect(view).to_have_attribute("data-state", "blocked")
    expect(page.get_by_test_id("listener-status")).to_contain_text("Not approved — can't play")
    expect(page.get_by_test_id("listener-text")).to_have_count(0)
    expect(view).not_to_contain_text("I do not want coffee")
    expect(page.get_by_test_id("listener-mock")).to_be_visible()
    expect(page.get_by_test_id("close-listener")).to_be_focused()
    page.keyboard.press("Tab"); page.keyboard.press("Tab")  # close -> flip -> wraps to close
    expect(page.get_by_test_id("close-listener")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(page.get_by_test_id("flip-listener")).to_be_focused()
    page.screenshot(path=f"{SHOTS}/1-blocked-en-light.png")
    close_listener(page, "escape")
    expect(page.get_by_test_id("show-listener")).to_be_focused()
    assert len(spoken(page)) == n, "opening the blocked view must not play anything"

    # helper edit: still blocked
    page.get_by_test_id("fix").click()
    page.get_by_role("radio", name="A helper types").click()
    page.get_by_test_id("fix-text").fill("I do NOT want coffee")
    page.get_by_test_id("fix-submit").click()
    expect(page.get_by_test_id("candidate-sentence")).to_have_text("I do NOT want coffee", timeout=5000)
    wait_preview_done(page)
    n = len(spoken(page))
    open_listener(page)
    expect(page.get_by_test_id("listener-status")).to_contain_text("Edited by a helper")
    expect(page.get_by_test_id("listener-text")).to_have_count(0)
    page.screenshot(path=f"{SHOTS}/2-helper-blocked.png")
    close_listener(page)
    assert len(spoken(page)) == n

    # confirm, then open while it plays: exact approved v2, opening/flipping/closing do not replay
    page.get_by_test_id("confirm").click()
    expect(page.get_by_test_id("playing-marker")).to_contain_text("Playing out loud", timeout=5000)
    open_listener(page)
    expect(view).to_have_attribute("data-state", "approved-playing")
    expect(page.get_by_test_id("listener-text")).to_have_text("I do NOT want coffee")
    expect(page.get_by_test_id("listener-status")).to_contain_text("Playing")
    page.screenshot(path=f"{SHOTS}/3-playing-en-light.png")
    page.get_by_test_id("flip-listener").click()
    expect(page.get_by_test_id("flip-listener")).to_have_attribute("aria-pressed", "true")
    page.wait_for_timeout(400)  # let the turn finish (instant with reduced motion)
    rot = page.evaluate("getComputedStyle(document.querySelector('[data-testid=listener-text]').parentElement).transform")
    assert rot.startswith("matrix(-1"), rot  # rotated 180 degrees
    page.screenshot(path=f"{SHOTS}/4-flipped.png")
    expect(view).to_have_attribute("data-state", "approved-ended", timeout=6000)
    expect(page.get_by_test_id("listener-status")).to_contain_text("Finished playing")
    expect(page.get_by_test_id("listener-text")).to_have_text("I do NOT want coffee")
    page.screenshot(path=f"{SHOTS}/5-ended.png")
    view.click(position={"x": 30, "y": 300})  # tap anywhere closes
    expect(view).to_have_count(0)
    open_listener(page); close_listener(page)
    page.wait_for_timeout(500)
    assert spoken(page)[n:] == ["I do NOT want coffee"], spoken(page)[n:]  # exactly one playback

    # cancel while playing: closed view, Stop, reopen -> cancelled, no text
    record(page)
    expect(page.get_by_test_id("candidate-sentence")).to_have_text("Can you open the window", timeout=5000)
    wait_preview_done(page)
    page.get_by_test_id("confirm").click()
    expect(page.get_by_test_id("playing-marker")).to_contain_text("Playing out loud", timeout=5000)
    page.get_by_test_id("stop").click()
    open_listener(page)
    expect(page.get_by_test_id("listener-status")).to_contain_text("Cancelled")
    expect(page.get_by_test_id("listener-text")).to_have_count(0)
    close_listener(page)
    assert not errors, errors
    b.close()

    # ---------- 2. Turkish UI, dark theme, long Turkish sentence on a narrow phone ----------
    for vp, name in [((360, 640), "portrait"), ((640, 360), "landscape")]:
        b, page, errors = run(p, lang="tr", theme="dark", viewport=vp)
        record(page)
        expect(page.get_by_test_id("candidate-sentence")).to_be_visible(timeout=5000)
        wait_preview_done(page)
        open_listener(page)
        expect(page.get_by_test_id("listener-status")).to_contain_text("Onaylanmadı — çalınamaz")
        page.screenshot(path=f"{SHOTS}/6-blocked-tr-dark-{name}.png")
        close_listener(page)
        page.get_by_test_id("fix").click()
        page.get_by_test_id("fix-text").fill(LONG_TR)
        page.get_by_test_id("fix-submit").click()
        expect(page.get_by_test_id("candidate-sentence")).to_have_text(LONG_TR, timeout=5000)
        wait_preview_done(page)
        page.evaluate("window.__speakMs = 6000")
        page.get_by_test_id("confirm").click()
        expect(page.get_by_test_id("playing-marker")).to_be_visible(timeout=5000)
        open_listener(page)
        expect(page.get_by_test_id("listener-status")).to_contain_text("Çalıyor")
        txt = page.get_by_test_id("listener-text")
        expect(txt).to_have_text(LONG_TR)
        assert no_horizontal_overflow(page), "sentence overflows sideways"
        # controls never cover the sentence: they live in their own row below the scroll area
        overlap = page.evaluate("""() => {
          const t = document.querySelector('[data-testid=listener-text]').closest('.overflow-y-auto').getBoundingClientRect();
          const hit = (c) => c.left < t.right - 1 && c.right > t.left + 1 && c.top < t.bottom - 1 && c.bottom > t.top + 1;
          return ['close-listener', 'flip-listener'].some((id) => hit(document.querySelector(`[data-testid=${id}]`).getBoundingClientRect()));
        }""")
        assert not overlap, "controls overlap the sentence area"
        page.screenshot(path=f"{SHOTS}/7-long-tr-dark-{name}.png")
        close_listener(page)
        assert not errors, errors
        b.close()

    # ---------- 3. Reduced motion: no pulse / spin / rotate transition ----------
    b, page, errors = run(p, reduced=True)
    record(page)
    expect(page.get_by_test_id("candidate-sentence")).to_be_visible(timeout=5000)
    wait_preview_done(page)
    page.get_by_test_id("confirm").click()
    expect(page.get_by_test_id("playing-marker")).to_be_visible(timeout=5000)
    open_listener(page)
    expect(page.get_by_test_id("listener-view")).to_have_attribute("data-state", "approved-playing")
    anim = page.evaluate("getComputedStyle(document.querySelector('[data-testid=listener-status] > span')).animationName")
    assert anim == "none", anim
    assert not errors, errors
    b.close()

    # ---------- 4. 200% text zoom (root font size) keeps the whole sentence ----------
    b, page, errors = run(p, viewport=(390, 844))
    page.add_style_tag(content="html{font-size:200%}")
    record(page)
    expect(page.get_by_test_id("candidate-sentence")).to_be_visible(timeout=5000)
    wait_preview_done(page)
    page.get_by_test_id("fix").click()
    page.get_by_test_id("fix-text").fill(LONG_TR)
    page.get_by_test_id("fix-submit").click()
    expect(page.get_by_test_id("candidate-sentence")).to_have_text(LONG_TR, timeout=5000)
    wait_preview_done(page)
    page.evaluate("window.__speakMs = 6000")
    page.get_by_test_id("confirm").click()
    expect(page.get_by_test_id("playing-marker")).to_be_visible(timeout=5000)
    open_listener(page)
    expect(page.get_by_test_id("listener-text")).to_have_text(LONG_TR)
    assert no_horizontal_overflow(page)
    page.screenshot(path=f"{SHOTS}/8-zoom200.png")
    assert not errors, errors
    b.close()

print("LISTENER E2E OK. screenshots in", SHOTS)
