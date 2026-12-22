"""Dominios con el HTML, estilos y controles del panel en Chromium, sin red."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
VIEW = ROOT / "app/modules/dominios/web"
WEB = ROOT / "web"
NAME = "a" * 60 + ".example.com"


def serve(route):
    path = route.request.url.split(".test/")[1]
    if not path:
        sheet = (WEB / "index.html").read_text().split('<div id="usheet"', 1)[1].split("<!--", 1)[0]
        html = (VIEW / "view.html").read_text().replace('data-view="dominios" hidden', 'data-view="dominios"')
        route.fulfill(content_type="text/html", body=f"""
            <!doctype html><link rel="stylesheet" href="/app.css"><link rel="stylesheet" href="/style.css">
            {html}<div id="usheet"{sheet}
            <script type="module">import {{ init, show }} from "./dominios.js"; init(); await show();</script>""")
    elif path in ("api/dominios", "api/dominios/hosts/1/disable"):
        route.fulfill(json={"connected": True, "panel_port": 9300, "suggestions": [],
                            "hosts": [{"domains": [NAME], "id": 1, "enabled": not path.endswith("/disable"), "managed": True,
                                       "port": 80, "forward": f"http://{NAME}:80", "cert_id": 1}],
                            "certs": [{"id": 1, "name": NAME, "domains": [NAME], "used_by": [1],
                                       "days": 120, "provider": "letsencrypt"}]})
    elif path == "js/registry.js":
        route.fulfill(content_type="text/javascript", body="export const loaded = [];")
    elif path == "js/settings.js":
        route.fulfill(content_type="text/javascript", body="export const isTab = null, openSettings = null;")
    elif path in ("app.css", "js/api.js", "js/ui.js", "js/modules.js"):
        route.fulfill(path=WEB / path)
    elif path in ("style.css", "dominios.js", "certs.js"):
        route.fulfill(path=VIEW / path)
    else:
        route.abort()


def contrast(node):
    colors = node.evaluate("""n => {
        let bg = n;
        while (getComputedStyle(bg).backgroundColor === "rgba(0, 0, 0, 0)") bg = bg.parentElement;
        return [getComputedStyle(n).color, getComputedStyle(bg).backgroundColor];
    }""")

    def luminance(rgb):
        values = [int(x) / 255 for x in re.findall(r"\d+", rgb)]
        linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in values]
        return sum(v * w for v, w in zip(linear, (.2126, .7152, .0722)))

    dark, light = sorted(map(luminance, colors))
    return (light + .05) / (dark + .05)


def test_keyboard_and_mobile_sheet():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).exists():
            pytest.skip("sin Chromium")
        browser = driver.chromium.launch(channel="chromium")
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.route("**/*", serve)
        page.goto("http://panel.test/")
        host = page.locator("button.dom-main")
        host.wait_for(timeout=4000)
        for selector in ("#dom-hosts .dom-sub", "#dom-hosts .badge", "#dom-new", "#dom-tabs .seg-btn:not(.active)"):
            assert contrast(page.locator(selector)) >= 4.5, selector
        switch = page.locator("#dom-switch-1")
        switch.press("Space")
        pw.expect(switch).not_to_be_checked()
        pw.expect(page.locator("#dom-hosts .badge")).to_have_text("Apagado")  # ya repintado: lo que se mide es lo nuevo
        pw.expect(switch).to_be_focused()
        assert contrast(page.locator("#dom-hosts .badge")) >= 4.5
        host.press("Enter")
        assert page.locator("#usheet").is_visible()
        for selector in ("#view-dominios .scroll", ".sheet-titles", "#us-body"):
            assert page.locator(selector).evaluate("n => n.scrollWidth <= n.clientWidth"), selector
        assert page.locator("#us-close:focus").count()
        page.keyboard.press("Shift+Tab")
        assert page.locator("#us-body button:focus").inner_text() == "Borrar dominio"
        page.keyboard.press("Tab")
        assert page.locator("#us-close:focus").count()
        page.keyboard.press("Escape")
        assert not page.locator("#usheet").is_visible()
        assert page.locator("button.dom-main:focus").count()
        page.locator('[data-pane="certs"].seg-btn').press("Enter")
        assert page.locator('[aria-pressed="true"]').inner_text() == "Certificados"
        assert page.locator("#dom-certs").is_visible()
        assert page.get_by_role("button", name=f"Renovar certificado {NAME}").is_visible()
        assert page.locator("#view-dominios .scroll").evaluate("n => n.scrollWidth <= n.clientWidth")
        browser.close()
