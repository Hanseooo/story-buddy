// Browsers read "\" as "/" and drop tabs and newlines, so "/\evil.com" leaves the site.
// Parsing against a placeholder origin applies the same rules.
export function safe(path: string): string | null {
  if (!path.startsWith("/") || path.startsWith("//")) return null;
  const base = "https://local.invalid";
  return new URL(path, base).origin === base ? path : null;
}
