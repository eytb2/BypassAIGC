// docx-preview 的文本可能跨多个 run。按正文节点顺序累计偏移，不能用
// indexOf(选中文字)，否则同一段里的第二次出现会指向第一处。
export function bodyParagraphs(container) {
  return Array.from(container.querySelectorAll('section.docx-standard-doc article > p'));
}

// docx-preview 用 br 和独立的 em 空格渲染软换行及制表符。
// 仅在整段能与服务端逐字对齐时恢复对应文本节点，保留其余 run 和原生空格。
export function alignWordWhitespace(container, paragraphs) {
  const blocks = bodyParagraphs(container);
  for (const paragraph of paragraphs) {
    const expected = paragraph.sentences.map(s => s.current_text).join('');
    const block = blocks[paragraph.index];
    if (!block || !/[\n\t]/.test(expected) || block.textContent === expected) continue;
    const walker = document.createTreeWalker(block, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    const changes = [];
    let line = '';
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (node.nodeName === 'BR') {
        changes.push([node, '\n']);
        line += '\n';
      } else if (node.nodeType === Node.TEXT_NODE) {
        if (node.nodeValue === '\u2003' && expected[line.length] === '\t') {
          changes.push([node, '\t']);
          line += '\t';
        } else {
          line += node.nodeValue;
        }
      }
    }
    if (line === expected) {
      for (const [node, value] of changes) node.replaceWith(document.createTextNode(value));
    }
  }
}

function boundary(node, offset, blocks) {
  const block = (node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement)?.closest('p');
  const index = blocks.indexOf(block);
  if (index < 0) return null;
  const before = document.createRange();
  before.selectNodeContents(block);
  before.setEnd(node, offset);
  return { index, offset: before.toString().length };
}

export function readSelection(container, session) {
  const sel = window.getSelection();
  if (!sel?.rangeCount || sel.isCollapsed || !sel.toString().trim()) return null;
  const range = sel.getRangeAt(0);
  if (!container.contains(range.commonAncestorContainer)) return null;
  const blocks = bodyParagraphs(container);
  const from = boundary(range.startContainer, range.startOffset, blocks);
  const to = boundary(range.endContainer, range.endOffset, blocks);
  const mismatch = '无法准确定位选区，请退出预览后在正文段落内重新划选';
  if (!from || !to) throw new Error(mismatch);
  const parts = [];
  let covered = '';
  for (let i = from.index; i <= to.index; i++) {
    const sentences = session.paragraphs[i]?.sentences;
    const block = blocks[i];
    if (!sentences || sentences.map(s => s.current_text).join('') !== block.textContent) {
      throw new Error(mismatch);
    }
    const left = i === from.index ? from.offset : 0;
    const right = i === to.index ? to.offset : block.textContent.length;
    covered += block.textContent.slice(left, right);
    let offset = 0;
    for (const sentence of sentences) {
      const current = sentence.current_text;
      const start = Math.max(0, left - offset);
      // 跨行划选时保留句尾的软换行，避免采纳后合并相邻两行。
      const end = Math.min(current.replace(/\n+$/, '').length, right - offset);
      offset += current.length;
      if (end <= start) continue;
      const text = current.slice(start, end);
      if (!text.trim()) continue;
      // DOM 使用 UTF-16，服务端的字符串切片使用 Unicode 码点。
      parts.push({ sentence_id: sentence.id, start: Array.from(current.slice(0, start)).length,
        text, prefix: current.slice(0, start), suffix: current.slice(end) });
    }
  }
  if (!parts.length || covered !== range.toString()) throw new Error(mismatch);
  const rect = range.getBoundingClientRect();
  return { parts, revision: session.revision || 0,
    x: Math.max(8, Math.min(rect.left, window.innerWidth - 340)),
    y: rect.top >= 56 ? rect.top - 50 : Math.min(rect.bottom + 6, window.innerHeight - 52) };
}
