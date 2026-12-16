import { getLang } from "../i18n";

/** Format a byte count as KB or MB using the active UI language's decimal mark. */
export function formatBytes(bytes: number): string {
  if (bytes < 1024 * 1024) {
    return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  }
  const mb = (bytes / (1024 * 1024)).toFixed(1);
  return `${getLang() === "en" ? mb : mb.replace(".", ",")} MB`;
}
