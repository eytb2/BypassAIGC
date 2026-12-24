export const CNKI_REWRITE = 'cnki_rewrite';

export const rewriteMode = {
  id: CNKI_REWRITE,
  title: '知网降重',
  desc: '逐段改写，直接查看原文与改稿',
  badge: '自动改写',
  principleTitle: '保留原件，直接生成一份改稿',
  principleSummary: '按段落检查中文表达，结合上下文修改词语和句式。改动的句子标绿，未找到合适改法的文字保留原样。',
  mechanism: '默认只用本地规则。AI 通读复核可撤销不当替换或写批注。AI 上下文改写还可以结合前后段重写原句。两种 AI 方式均需本次主动开启。可逐处对比、还原或编辑并导出 Word。此功能不接入知网，也不预测分数。',
  tags: ['按段落处理', '保留原件', '修改对比'],
};

export const rewriteMethods = [
  { id: 'local', name: '本地规则', description: '仅在本服务内处理，无需调用模型。' },
  { id: 'review', name: 'AI 通读复核', description: 'AI 只能撤销已有替换或添加批注，保留原稿和本地规则的措辞。' },
  { id: 'context', name: 'AI 上下文改写', description: 'AI 结合前后段改写正文，也会读到本地规则未改的句子。数字、引文、句界或保护词校验失败时保留整段原文。' },
];

export function matchesRewriteMethod(method, data) {
  return rewriteMethods.some(item => item.id === method) && data?.processing_mode === CNKI_REWRITE &&
    (data.ai_review === true) === (method === 'review') &&
    (data.ai_rewrite === true) === (method === 'context');
}

export function hasReview(session) {
  return session?.processing_mode === CNKI_REWRITE && Boolean(session.ai_review || session.ai_rewrite);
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

export function reviewMarkdown(session) {
  const entries = reviewEntries(session);
  if (!entries.length) return '';
  const lines = [session.ai_rewrite ? '## AI 上下文改写批注' : '## AI 通读复核记录', ''];
  for (const { sentence, paragraph, stale } of entries) {
    const { note, reverted, text } = sentence.review;
    lines.push('### 第 ' + paragraph + ' 段' + (stale ? '（正文已变动，记录对应旧稿）' : ''), '');
    // Indented code blocks keep model notes and source text inert in Markdown.
    const add = value => lines.push(...value.split(/\r\n?|\n/).map(line => '    ' + line));
    add('复核时的文字　' + text);
    for (const e of reverted || []) add('已撤销替换　' + e.before + ' → ' + e.after);
    if (note) add('批注　' + note);
    lines.push('');
  }
  return lines.join('\n') + '\n';
}
