export const CNKI_REWRITE = 'cnki_rewrite';

export const rewriteMode = {
  id: CNKI_REWRITE,
  title: '知网降重',
  desc: '逐段改写，直接查看原文与改稿',
  badge: '自动改写',
  principleTitle: '保留原件，直接生成一份改稿',
  principleSummary: '按段落检查中文表达，结合上下文修改词语和句式。改动的句子标绿，未找到合适改法的文字保留原样。',
  mechanism: '默认只用本地规则。AI 通读复核会核对替换依据，也可只给原稿加批注。AI 上下文改写可以结合前后段重写原句。两种 AI 方式均需本次主动开启。修改覆盖仅统计文字变化，不接入知网或预测分数。',
  tags: ['按段落处理', '保留原件', '修改对比'],
};

export const rewriteMethods = [
  { id: 'local', name: '本地规则', description: '仅在本服务内处理，无需调用模型。' },
  { id: 'review', name: 'AI 通读复核', description: '只撤销有具体依据的语病、事实或语义问题，保留单纯措辞差异。替代表达由你确认，黄色批注不改正文。' },
  { id: 'context', name: 'AI 上下文改写', description: 'AI 结合前后段改写正文，也会读到本地规则未改的句子。数字、引文、句界或保护词校验失败时保留整段原文。' },
];

export function matchesRewriteMethod(method, data) {
  const notesOnly = method === 'notes';
  return (notesOnly || rewriteMethods.some(item => item.id === method)) && data?.processing_mode === CNKI_REWRITE &&
    (data.notes_only === true) === notesOnly &&
    (data.ai_review === true) === (method === 'review' || notesOnly) &&
    (data.ai_rewrite === true) === (method === 'context');
}

// Compare the saved text to the input of this pass. A fork may have inherited
// already accepted changes. Author edits and restores update the view immediately.
export function rewriteCoverage(session) {
  if (!session?.scope_recorded || session.processing_mode !== CNKI_REWRITE) return null;
  const whole = [], partial = [], skipped = [];
  let total = 0, changed = 0;
  for (const p of session.paragraphs || []) {
    const included = p.sentences.filter(s => s.rewrite_scope);
    if (!included.length) continue;
    const untouched = [];
    for (const s of included) {
      const entry = { paragraph: p.index + 1, sentence: s };
      if (!['checked', 'legacy'].includes(s.rewrite_scope)) {
        skipped.push(entry);
        continue;
      }
      total++;
      if (s.current_text !== (s.scope_before ?? s.original_text)) changed++;
      else untouched.push(entry);
    }
    if (!untouched.length) continue;
    if (untouched.length === included.length && session.scope_recorded !== 'partial') {
      whole.push({ ...untouched[0], count: untouched.length, entries: untouched });
    } else {
      partial.push(...untouched);
    }
  }
  return { total, changed, whole, partial, skipped };
}

export function hasReview(session) {
  return session?.processing_mode === CNKI_REWRITE && Boolean(session.ai_review || session.ai_rewrite);
}

export function coverageMarkdown(session) {
  if (session?.notes_only) return '';
  const data = rewriteCoverage(session);
  if (!data) return '';
  const scope = session.scope_recorded === 'partial' ? '本次选定范围' : '全文修改覆盖';
  const lines = ['## ' + scope, '', '对照本次输入，当前已改 ' + data.changed + ' / ' + data.total +
    ' 个句段（含标题）。修改数量无法预测检测分数。'];
  if (session.scope_recorded === 'legacy') lines.push('按旧版原文重建范围，未记录逐句检查状态。');
  for (const [label, rows] of [['整段未改', data.whole], ['部分句段未改', data.partial], ['跳过', data.skipped]]) {
    if (rows.length) lines.push('', '- ' + label + '涉及第 ' + [...new Set(rows.map(r => r.paragraph))].join('、') + ' 段。');
  }
  return lines.join('\n') + '\n\n';
}

export const rewriteScope = {
  full: '检查整篇正文，保留没有合适改法的句子',
  review: '只检查标记为待复查的句子',
  selection: '只检查在正文或列表中勾选的句子',
};

// Positions refer to Unicode code points in the source. Never attribute old
// replacements to text that has since been restored or edited by hand.
export function rewriteChunks(sentence) {
  const change = sentence?.rewrite;
  if (!change?.edits?.length || change.after !== sentence.current_text) return null;
  const source = Array.from(change.before);
  const chunks = [];
  let pos = 0;
  for (const edit of change.edits) {
    const end = edit.start + Array.from(edit.before).length;
    if (edit.start < pos || source.slice(edit.start, end).join('') !== edit.before) return null;
    const same = source.slice(pos, edit.start).join('');
    if (same) chunks.push({ before: same, after: same });
    chunks.push(edit);
    pos = end;
  }
  const tail = source.slice(pos).join('');
  if (tail) chunks.push({ before: tail, after: tail });
  return chunks.map(c => c.after).join('') === change.after ? chunks : null;
}

// Annotations have their own index. An unchanged sentence can be annotated
// without becoming an edit, a pending manual review, or a generation target.
export function reviewEntries(session) {
  if (!hasReview(session)) return [];
  return (session.paragraphs || []).flatMap(p => (p.sentences || [])
    .filter(s => s.review?.note || s.review?.reverted?.length)
    .map(sentence => ({ sentence, paragraph: p.index + 1, stale: sentence.review.text !== sentence.current_text })));
}

// Keep the two reading orders independent. A restored sentence can still have
// needs_mod set, and a note can be attached to text that was never changed.
export function rewriteIndex(session) {
  const reviews = reviewEntries(session);
  const changes = (session.paragraphs || []).flatMap(p => (p.sentences || [])
    .filter(s => typeof s.current_text === 'string' && s.current_text !== s.original_text)
    .map(sentence => ({ sentence, paragraph: p.index + 1 })));
  const live = reviews.filter(entry => !entry.stale);
  const first = live[0] || changes[0] || reviews[0];
  return { reviews, changes, live, first };
}

export function rewriteNavigation(index, id, preferred = 'auto') {
  const review = index.reviews.findIndex(entry => entry.sentence.id === id);
  const change = index.changes.findIndex(entry => entry.sentence.id === id);
  let view = preferred;
  if (view === 'list' && review < 0) view = 'overview';
  if (view !== 'overview' && view !== 'list') {
    if (preferred === 'changes' && change >= 0) view = 'changes';
    else if (review >= 0) view = 'reviews';
    else if (change >= 0) view = 'changes';
    else view = id ? 'source' : 'overview';
  }
  const items = index[view] || [];
  const position = view === 'reviews' ? review : view === 'changes' ? change : -1;
  return {
    view, position, total: items.length,
    previous: items[position - 1]?.sentence.id,
    next: items[position + 1]?.sentence.id,
    // Stay on the same sentence when it belongs to both tabs.
    reviewId: (index.reviews[review] || index.live[0] || index.reviews[0])?.sentence.id,
    changeId: (index.changes[change] || index.changes[0])?.sentence.id,
  };
}

// A model can cite an internal zero-based paragraph as （p7）. Interpret it
// only when the following quote occurs in that paragraph. Keep page numbers,
// uncertain references and the stored note untouched.
export function reviewNoteParts(note, paragraphs) {
  const parts = [];
  let start = 0;
  for (const match of note.matchAll(/[（(]p(\d+)[）)]/g)) {
    const end = match.index + match[0].length;
    const quote = note.slice(end).match(/^[^“"\n]{0,10}[“"]([^”"\n]{2,100})[”"]/u)?.[1];
    if (!quote) continue;
    const target = paragraphs.find(p => p.index === Number(match[1]));
    const source = target?.sentences?.find(s => s.id?.startsWith('p' + match[1] + '_') && s.current_text?.includes(quote));
    if (!source) continue;
    parts.push(note.slice(start, match.index), { paragraph: target.index + 1, text: source.current_text });
    start = end;
  }
  parts.push(note.slice(start));
  return parts;
}

export function reviewMarkdown(session) {
  const entries = reviewEntries(session);
  if (!entries.length) return '';
  const lines = [session.ai_rewrite ? '## AI 上下文改写批注' : session.notes_only ? '## 仅加批注' : '## AI 通读复核记录', ''];
  for (const { sentence, paragraph, stale } of entries) {
    const { note, reverted, text, alternative } = sentence.review;
    lines.push('### 第 ' + paragraph + ' 段' + (stale ? '（正文已变动，记录对应旧稿）' : ''), '');
    // Indented code blocks keep model notes and source text inert in Markdown.
    const add = value => lines.push(...value.split(/\r\n?|\n/).map(line => '    ' + line));
    add('复核时的文字　' + text);
    for (const e of reverted || []) add('已撤销替换　' + e.before + ' → ' + e.after + (e.reason ? '　' + e.reason : ''));
    if (alternative) add('复核提出的替代表达　' + alternative.text);
    if (note) add('批注　' + note);
    lines.push('');
  }
  return lines.join('\n') + '\n';
}
