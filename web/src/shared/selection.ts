/** 拖选复制文本时不误触点击操作：有选区时忽略这次点击。 */
export function hasTextSelection(): boolean {
  if (typeof window === 'undefined' || !window.getSelection) return false;
  return Boolean(window.getSelection()?.toString().trim());
}
