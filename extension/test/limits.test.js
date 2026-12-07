// @ts-check
import assert from "node:assert/strict";
import { test } from "node:test";
import { declaredTooLarge, downloadLooksPdf, hasPdfMagic, readBounded } from "../lib/limits.js";

/** @param {number[]} sizes */
function streamOf(sizes) {
  let i = 0;
  let cancelled = false;
  return {
    get cancelled() {
      return cancelled;
    },
    getReader() {
      return {
        async read() {
          if (i >= sizes.length) return { done: true };
          return { done: false, value: new Uint8Array(sizes[i++]).fill(65) };
        },
        async cancel() {
          cancelled = true;
        },
      };
    },
  };
}

test("恰好等于上限：通过", async () => {
  const r = await readBounded(streamOf([5, 5]), 10);
  assert.equal(r.ok, true);
  assert.equal(r.ok && r.data.length, 10);
});

test("超 1 字节：中止并取消读取", async () => {
  const s = streamOf([5, 6, 100]);
  const r = await readBounded(s, 10);
  assert.deepEqual(r, { ok: false, reason: "too_large" });
  assert.equal(s.cancelled, true);
});

test("分块边界：恰在块边界上的上限", async () => {
  assert.equal((await readBounded(streamOf([4, 4, 4]), 12)).ok, true);
  assert.equal((await readBounded(streamOf([4, 4, 4]), 11)).ok, false);
  assert.equal((await readBounded(streamOf([1, 1, 1, 1]), 3)).ok, false);
});

test("空流与零上限", async () => {
  const r = await readBounded(streamOf([]), 0);
  assert.equal(r.ok && r.data.length, 0);
  assert.equal((await readBounded(streamOf([1]), 0)).ok, false);
});

test("读出的字节顺序正确", async () => {
  const chunks = [new Uint8Array([1, 2]), new Uint8Array([3])];
  let i = 0;
  const r = await readBounded({ getReader: () => ({ read: async () => (i < 2 ? { done: false, value: chunks[i++] } : { done: true }) }) }, 10);
  assert.deepEqual(r.ok && Array.from(r.data), [1, 2, 3]);
});

test("declaredTooLarge", () => {
  assert.equal(declaredTooLarge("11", 10), true);
  assert.equal(declaredTooLarge("10", 10), false);
  assert.equal(declaredTooLarge(null, 10), false);
  assert.equal(declaredTooLarge("abc", 10), false);
});

test("魔数检查", () => {
  const enc = (/** @type {string} */ s) => new TextEncoder().encode(s);
  assert.equal(hasPdfMagic(enc("%PDF-1.7 ...")), true);
  assert.equal(hasPdfMagic(enc("%PDF")), false);
  assert.equal(hasPdfMagic(enc("<html>")), false);
  assert.equal(hasPdfMagic(new Uint8Array(0)), false);
  assert.equal(hasPdfMagic(enc(" %PDF-1.7")), false);
});

test("downloadLooksPdf：mime 为 pdf 即是；通用二进制 mime 或空 mime 看 .pdf 后缀；html 与 .htm 不是", () => {
  assert.equal(downloadLooksPdf({ mime: "application/pdf", filename: "a.bin" }), true);
  assert.equal(downloadLooksPdf({ mime: "Application/PDF; charset=x", filename: "" }), true);
  for (const mime of ["application/octet-stream", "binary/octet-stream", "", undefined]) {
    assert.equal(downloadLooksPdf({ mime, filename: "C:\\dl\\A.PDF" }), true, String(mime));
    assert.equal(downloadLooksPdf({ mime, filename: "C:\\dl\\a.htm" }), false, String(mime));
    assert.equal(downloadLooksPdf({ mime, filename: "a.pdf.html" }), false, String(mime));
    assert.equal(downloadLooksPdf({ mime }), false, String(mime));
  }
  assert.equal(downloadLooksPdf({ mime: "text/html", filename: "a.pdf" }), false);
  assert.equal(downloadLooksPdf({ mime: "text/html", filename: "a.htm" }), false);
});
