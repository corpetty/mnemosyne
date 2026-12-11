import { toastState } from '$lib/stores/toast.svelte.js';

/** Copy text and say so; a clipboard that refuses (no focus, no permission) says that
 * instead of failing silently in an unhandled rejection. */
export async function copyText(text: string, done: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    toastState.info(done);
    return true;
  } catch {
    toastState.error('Could not copy to the clipboard');
    return false;
  }
}

/** Copy markdown as rich text (HTML, for pasting into documents, mail or chat) with the markdown
 * itself as the plain-text form. A leading YAML frontmatter block is left out of the HTML. Where
 * the clipboard takes only text, the markdown is copied and the toast says so. */
export async function copyRich(markdown: string, done: string): Promise<boolean> {
  const { marked } = await import('marked');
  const DOMPurify = (await import('dompurify')).default;
  const body = markdown.replace(/^---\n[\s\S]*?\n---\n/, '');
  const html = DOMPurify.sanitize(await marked.parse(body, { gfm: true }));
  try {
    if (typeof ClipboardItem === 'undefined') throw new Error('no rich clipboard');
    await navigator.clipboard.write([
      new ClipboardItem({
        'text/html': new Blob([html], { type: 'text/html' }),
        'text/plain': new Blob([markdown], { type: 'text/plain' })
      })
    ]);
    toastState.info(done);
    return true;
  } catch {
    return copyText(markdown, 'Copied as markdown (this clipboard takes only text)');
  }
}
