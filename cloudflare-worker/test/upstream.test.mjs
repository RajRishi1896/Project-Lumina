import test from "node:test";
import assert from "node:assert/strict";

import { buildUpstreamUrl } from "../src/index.js";

test("upstream URL stays on the validated tunnel origin", () => {
  const tunnel = "https://abc.trycloudflare.com";
  const target = buildUpstreamUrl(
    tunnel,
    "//attacker.example/path",
    "?next=1",
  );
  assert.equal(target.origin, tunnel);
  assert.equal(target.pathname, "//attacker.example/path");
  assert.equal(target.search, "?next=1");
});

test("normal upstream URL preserves path and query", () => {
  const target = buildUpstreamUrl(
    "https://abc.trycloudflare.com",
    "/resolve/LUMINA-0123ABCD",
    "?x=1",
  );
  assert.equal(
    target.href,
    "https://abc.trycloudflare.com/resolve/LUMINA-0123ABCD?x=1",
  );
});
