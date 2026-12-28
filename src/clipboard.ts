// Game Mode's CEF can deny the async API outside a user gesture. Preserve
// newlines and return focus to the field the user was about to paste into.
export async function copyText(text: string): Promise<boolean> {
  const previous = document.activeElement;
  const input = document.createElement("textarea");
  input.value = text;
  input.readOnly = true;
  input.tabIndex = -1;
  input.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
  try {
    document.body.appendChild(input);
    input.focus({ preventScroll: true });
    input.select();
    if (document.execCommand("copy")) return true;
  } catch {
    // Older and newer Steam builds may expose different clipboard APIs.
  } finally {
    input.remove();
    if (previous instanceof HTMLElement && previous.isConnected) {
      previous.focus({ preventScroll: true });
    }
  }
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}
