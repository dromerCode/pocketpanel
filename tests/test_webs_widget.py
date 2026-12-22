"""El JS del widget Webs, en node y con un DOM mínimo: webs.js de verdad, lo demás de mentira."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent

API = """
export const api = (...a) => globalThis.apiCall(...a);
export const el = (tag, attrs, ...children) => ({ tag, attrs, children, focus() { globalThis.focused = this; } });
export const toast = (msg) => globalThis.toasts.push(msg);
"""
WIDGETS = "export const layoutReady = globalThis.layout;\n"
MODULES = "export const field = (f, v) => ({ node: { f }, get: () => v });\n"
UI = """
export const initSheet = () => {};
export const closeSheet = () => { globalThis.sheet = null; };
export const openSheet = (title, sub, ...body) => { globalThis.sheet = { title, body }; };
"""

TESTS = r"""
import assert from "node:assert/strict";
import { test, beforeEach } from "node:test";

globalThis.layout = new Promise((r) => { globalThis.layoutLoaded = r; });
const { loadWebs, initWebs } = await import("./webs.js");

let w, list, check, edit, calls, last, log;
const answer = (t) => { globalThis.apiCall = async (path, opts) => { calls++; last = [path, opts]; log.push(last); return t; }; };
const settings = { extra: [], interval: 5, cert_warn_days: 14, strict_http: true };

beforeEach(() => {
  calls = 0;
  log = [];
  globalThis.toasts = [];
  globalThis.sheet = null;
  w = { hidden: false, dataset: {}, addEventListener() {} };
  list = { replaceChildren(...c) { this.items = c; } };
  check = {}; edit = {};
  globalThis.document = {
    querySelector: () => w,
    getElementById: (id) => ({ "webs-list": list, "webs-check": check, "webs-edit": edit })[id],
  };
  answer({ sites: [], settings, npm: false });
});

test("sin nada que vigilar, mensaje de vacío", async () => {
  globalThis.layoutLoaded();
  await loadWebs();
  assert.equal(list.items.length, 1);
  assert.match(JSON.stringify(list.items[0]), /Sin webs/);
});

test("con webs, filas con su origen y el certificado", async () => {
  answer({ sites: [{ url: "https://a.example.com", name: "a.example.com", ok: true, ms: 12, cert_days: 9, source: "npm" }],
           settings, npm: true });
  await loadWebs();
  assert.equal(list.items.length, 1);
  const row = JSON.stringify(list.items[0]);
  assert.match(row, /NPM/);
  assert.match(row, /cert-warn/);
  assert.match(row, /🔒 9 d/);
});

test("el aviso sigue el umbral elegido", async () => {
  for (const days of [1, 8, 20]) {
    answer({ sites: [{ cert_days: days + 1 }, { cert_days: days }], settings: { ...settings, cert_warn_days: days } });
    await loadWebs();
    assert.doesNotMatch(JSON.stringify(list.items[0]), /cert-(bad|warn)/);
    assert.match(JSON.stringify(list.items[1]), days <= 3 ? /cert-bad/ : /cert-warn/);
  }
});

test("el código se ve, cuente como caída o no", async () => {
  const site = { url: "https://a.example.com", name: "a.example.com" };
  answer({ sites: [{ ...site, ok: true, status: 404 }, { ...site, ok: false, status: 503, error: "HTTP 503" },
                   { ...site, ok: true, status: 200 }, { ...site, ok: false, status: 401, error: "HTTP 401" }], settings });
  await loadWebs();
  const [answers, down, fine, strict] = list.items.map((x) => JSON.stringify(x));
  assert.match(answers, /site-note.*Responde con 404/);
  assert.doesNotMatch(answers, /site-err|dot off/);
  assert.match(down, /site-err.*HTTP 503/);
  assert.match(strict, /site-err.*HTTP 401.*requiere autenticación/);
  assert.doesNotMatch(fine, /site-note|site-err/);
});

test("🔔 silencia y 🔕 vuelve a avisar; el foco sigue en el botón", async () => {
  const site = { url: "https://a.example.com", name: "a.example.com", ok: false, status: 502, error: "HTTP 502" };
  const button = () => list.items[0].children.find((x) => x?.tag === "button");
  answer({ sites: [{ ...site, muted: false }], settings });
  await loadWebs();
  assert.equal(button().attrs["aria-pressed"], "false");
  answer({ sites: [{ ...site, muted: true }], settings });
  await button().attrs.onclick();
  assert.deepEqual(last, ["/api/webs/muted", { method: "PUT", body: { url: site.url, muted: true } }]);
  assert.equal(button().attrs["aria-pressed"], "true");
  assert.equal(focused, button());
  assert.match(JSON.stringify(list.items[0]), /🔕.*HTTP 502/);
  await button().attrs.onclick();
  assert.equal(last[1].body.muted, false);
});

test("oculto no pide nada", async () => {
  w.hidden = true;
  await loadWebs();
  assert.equal(calls, 0);
});

test("⟳ comprueba en el servidor", async () => {
  initWebs();
  check.onclick();
  await new Promise((r) => setTimeout(r, 5));
  assert.deepEqual(last, ["/api/webs/check", { method: "POST" }]);
});

test("un error se enseña en la lista", async () => {
  globalThis.apiCall = async () => { throw new Error("sin conexión"); };
  await loadWebs();
  assert.match(JSON.stringify(list.items[0]), /sin conexión/);
});

test("✎ abre la hoja y guardar manda los ajustes", async () => {
  initWebs();
  await edit.onclick();
  assert.equal(sheet.title, "Webs");
  const save = sheet.body.at(-1).attrs.onclick;
  await save();
  const put = log.find(([p]) => p === "/api/webs/settings");
  assert.deepEqual(put[1], { method: "PUT", body: settings });
  assert.deepEqual(toasts, ["Guardado"]);
});
"""


@pytest.mark.skipif(not shutil.which("node"), reason="sin node")
def test_widget(tmp_path):
    shutil.copy(ROOT / "web" / "js" / "webs.js", tmp_path)
    for name, src in (("api.js", API), ("widgets.js", WIDGETS), ("modules.js", MODULES), ("ui.js", UI)):
        (tmp_path / name).write_text(src)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "t.mjs").write_text(TESTS)
    r = subprocess.run(["node", "--test", "--test-reporter=spec", "t.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr


def test_widget_is_always_there_with_the_old_id():
    html = (ROOT / "web" / "index.html").read_text()
    tag = re.search(r'<div class="w" data-w="sites"[^>]*>', html)[0]
    assert 'data-title="Webs"' in tag and "data-icon=" in tag and "data-desc=" in tag
    assert "data-absent" not in tag  # siempre se ve el ✎
