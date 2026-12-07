// @ts-check
// 有界读取与魔数检查：PDF 只在字节数不超过上限、且以 `%PDF-` 开头时才算数。

const MAGIC = [0x25, 0x50, 0x44, 0x46, 0x2d]; // %PDF-

/**
 * @param {Uint8Array} bytes
 * @returns {boolean}
 */
export function hasPdfMagic(bytes) {
  if (bytes.length < MAGIC.length) return false;
  return MAGIC.every((b, i) => bytes[i] === b);
}

/**
 * 响应头声明的长度已超上限就不必读了。头缺失或不是整数时返回 false，留给逐块读取判断。
 * @param {string | null | undefined} contentLength
 * @param {number} maxBytes
 * @returns {boolean}
 */
export function declaredTooLarge(contentLength, maxBytes) {
  if (!contentLength || !/^\d+$/.test(contentLength.trim())) return false;
  return Number(contentLength.trim()) > maxBytes;
}

/**
 * @typedef {Object} ChunkReader
 * @property {() => Promise<{done: boolean, value?: Uint8Array}>} read
 * @property {() => Promise<unknown>} [cancel]
 */

/**
 * 逐块读取，累计超过 maxBytes 立即中止（并取消底层读取）。恰好等于上限是允许的。
 * @param {{getReader: () => ChunkReader}} stream
 * @param {number} maxBytes
 * @returns {Promise<{ok: true, data: Uint8Array} | {ok: false, reason: "too_large"}>}
 */
export async function readBounded(stream, maxBytes) {
  const reader = stream.getReader();
  /** @type {Uint8Array[]} */
  const chunks = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    if (!value) continue;
    total += value.length;
    if (total > maxBytes) {
      try {
        await reader.cancel?.();
      } catch {
        // 取消失败不影响结论
      }
      return { ok: false, reason: "too_large" };
    }
    chunks.push(value);
  }
  const data = new Uint8Array(total);
  let off = 0;
  for (const c of chunks) {
    data.set(c, off);
    off += c.length;
  }
  return { ok: true, data };
}

/**
 * 浏览器下完的文件是否像 PDF（规格 09 第 0.2 节）。只看 mime 与文件名，不读文件内容；魔数由软件接住时再验。
 * @param {{mime?: string | null, filename?: string | null}} item  DownloadItem 的相关字段
 * @returns {boolean}
 */
export function downloadLooksPdf(item) {
  const mime = (item.mime ?? "").split(";")[0].trim().toLowerCase();
  if (mime === "application/pdf") return true;
  if (mime === "" || mime === "application/octet-stream" || mime === "binary/octet-stream") {
    return /\.pdf$/i.test((item.filename ?? "").trim());
  }
  return false;
}
