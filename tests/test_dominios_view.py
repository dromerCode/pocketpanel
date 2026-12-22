"""Interacciones de Dominios con un DOM mínimo y la API simulada."""
import shutil
import subprocess
from pathlib import Path

import pytest

VIEW = Path(__file__).parent.parent / "app/modules/dominios/web"

TEST = """
import assert from "node:assert/strict";
import { init, show, leave } from "./dominios.js";

const nodes = {};
globalThis.document = { getElementById: id => nodes[id] ??= {
  classList: { add() {} }, children: [], replaceChildren(...items) { this.items = items; }
} };
globalThis.request = async () => ({ connected: false });
await show();
assert.equal(nodes["dom-cols"].hidden, true);
assert.ok(JSON.stringify(nodes["dom-empty"]).includes("#modules/conexiones/npm"));

const host = { id: 7, domains: ["a.example.com"], port: 80, enabled: true, managed: true };
const state = { connected: true, hosts: [host], certs: [], suggestions: [], panel_port: 9300 };
const row = () => nodes["dom-hosts"].items[0].children;
globalThis.request = async () => ({ ...state, hosts: [{ ...host, protected: true }] });
await show();
assert.equal(nodes["dom-cols"].hidden, false);
assert.equal(row()[2].disabled, true);
row()[0].attrs.onclick();
assert.match(JSON.stringify(sheet), /propio panel/);
assert.doesNotMatch(JSON.stringify(sheet), /Borrar dominio/);
leave();
assert.equal(sheet, null);

globalThis.request = async () => state;
await show();
init();
const all = nodes["dom-check-all"];
globalThis.request = async path => {
  assert.equal(path, "/api/dominios/check");
  assert.equal(all.disabled, true);
  return { disabled: 1, results: [{ domain: "a.example.com", state: "bad",
    steps: [{ name: "Web", state: "bad", detail: "Error 502" }] }] };
};
await all.onclick();
assert.match(JSON.stringify(sheet), /1 con fallos/);
assert.match(JSON.stringify(sheet), /Error 502/);
assert.match(JSON.stringify(sheet), /apagados sin comprobar: 1/);
globalThis.request = async () => { throw Error("NPM sin conexión"); };
await all.onclick();
assert.match(JSON.stringify(sheet), /NPM sin conexión/);
assert.equal(all.disabled, false);
leave();
const toggle = row()[2];
toggle.checked = false;
globalThis.request = async (path, opts) => {
  assert.equal(path, "/api/dominios/hosts/7/disable");
  assert.equal(opts.method, "POST");
  assert.equal(toggle.disabled, true);
  throw Error("fallo simulado");
};
await toggle.onchange();
assert.equal(message, "fallo simulado");
assert.equal(toggle.checked, true);
assert.equal(toggle.disabled, false);

globalThis.request = async () => ({ ...state, hosts: [{ ...host, enabled: false }] });
toggle.checked = false;
await toggle.onchange();
assert.equal(row()[2].checked, false);
assert.match(nodes["dom-count"].textContent, /1 apagado/);

const cert = { id: 3, name: "viejo", domains: [], used_by: [], days: 60, provider: "letsencrypt" };
for (const [others, text, button] of [[[], /no lo usa nadie/, /Borrar/], [null, /no deja ver/, null],
  [["la redirección x.example.com"], /lo usa la redirección x/, /Renovar/]]) {
  globalThis.request = async () => ({ ...state, certs: [{ ...cert, others }] });
  await show();
  const shown = JSON.stringify(nodes["dom-certs"].items);
  assert.match(shown, text);
  if (button) assert.match(shown, button);
  if (!others || others.length) assert.doesNotMatch(shown, /Borrar/);
}

globalThis.request = async () => { throw Error("sin conexión"); };
await show();
assert.equal(nodes["dom-cols"].hidden, true);
assert.match(JSON.stringify(nodes["dom-empty"]), /sin conexión/);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="sin node")
def test_dominios_view(tmp_path):
    (tmp_path / "package.json").write_text('{"type":"module"}')
    shutil.copy(VIEW / "certs.js", tmp_path)
    (tmp_path / "dominios.js").write_text((VIEW / "dominios.js").read_text().replace('"/js/', '"./'))
    (tmp_path / "api.js").write_text("""
export const api = (...args) => globalThis.request(...args);
export const toast = msg => { globalThis.message = msg; };
export const el = (tag, attrs, ...children) => ({ tag, attrs, children, replaceChildren(...items) { this.children = items; } });
""")
    (tmp_path / "modules.js").write_text("""
export const renderChecks = (node, steps) => node.replaceChildren(...steps);
export function switchInput(checked) {
  const input = { checked, setAttribute() {} };
  return { input, node: input };
}
""")
    (tmp_path / "ui.js").write_text("""
export const focusSheet = () => {};
export const initSheet = () => {};
export const openSheet = (...args) => { globalThis.sheet = args; };
export const closeSheet = () => { globalThis.sheet = null; };
""")
    (tmp_path / "test.mjs").write_text(TEST)
    subprocess.run(["node", "test.mjs"], cwd=tmp_path, check=True, timeout=30)
