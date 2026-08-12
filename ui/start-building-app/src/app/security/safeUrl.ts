export function safeExternalHttpUrl(value?: string | null): string | undefined {
  if (!value) return undefined;
  try {
    const url = new URL(value);
    if (url.protocol === "https:") return url.toString();
    if (
      url.protocol === "http:" &&
      ["127.0.0.1", "localhost", "::1"].includes(url.hostname)
    ) {
      return url.toString();
    }
  } catch {
    // Invalid or relative external destinations stay hidden.
  }
  return undefined;
}
