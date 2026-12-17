import { escapeHtml } from './util.js';

// Renders the small markdown subset the AI writes in (headings, bold, italics, code, links,
// bullet and numbered lists, paragraphs). The text is escaped before any markup is added and
// only http(s) links are kept, so nothing the model or a scanned page says can inject HTML.
export function renderMarkdown(text) {
  const inline = raw => escapeHtml(raw)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^*\w])\*([^*\s][^*]*?)\*(?!\*)/g, '$1<em>$2</em>')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/gi, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');

  const html = [];
  let listTag = null;
  // The number the next numbered item gets. The model often numbers every item "1." or breaks a numbered
  // list with bullet points or blank lines, so the count is kept here and runs on until a heading or
  // paragraph ends the list.
  let count = 0;
  let paragraph = [];
  const flushParagraph = () => {
    if (paragraph.length) html.push(`<p>${paragraph.join('<br>')}</p>`);
    paragraph = [];
  };
  const closeList = () => {
    if (listTag) html.push(`</${listTag}>`);
    listTag = null;
  };

  String(text).split('\n').forEach(line => {
    const heading = line.match(/^#{1,6}\s+(.*)$/);
    const bullet = line.match(/^\s*[-*]\s+(.*)$/);
    const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (heading) {
      flushParagraph();
      closeList();
      count = 0;
      html.push(`<h4>${inline(heading[1])}</h4>`);
    } else if (bullet || numbered) {
      flushParagraph();
      const tag = bullet ? 'ul' : 'ol';
      if (listTag !== tag) {
        closeList();
        html.push(tag === 'ol' && count ? `<ol start="${count + 1}">` : `<${tag}>`);
        listTag = tag;
      }
      if (numbered) count += 1;
      html.push(`<li>${inline((bullet || numbered)[1])}</li>`);
    } else if (!line.trim()) {
      flushParagraph();
      closeList();
    } else {
      closeList();
      count = 0;
      paragraph.push(inline(line.trim()));
    }
  });
  flushParagraph();
  closeList();
  return html.join('');
}
