/**
 * RFC 4122 v4 id that also works on plain-HTTP pages.
 *
 * `crypto.randomUUID` is only exposed in secure contexts (HTTPS / localhost).
 * The 247 staging site is served over HTTP, so calling it directly crashes the
 * whole notification rules page. `crypto.getRandomValues` is available in
 * insecure contexts too; keep a last-resort fallback for older runtimes.
 */
export function randomId(): string {
  const c = globalThis.crypto;
  if (c && typeof c.randomUUID === "function") return c.randomUUID();
  const bytes = new Uint8Array(16);
  if (c && typeof c.getRandomValues === "function") c.getRandomValues(bytes);
  else for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
