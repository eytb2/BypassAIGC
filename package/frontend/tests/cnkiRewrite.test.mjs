import assert from 'node:assert/strict';
import test from 'node:test';
import { hasReview, matchesRewriteMethod, rewriteMethods, rewriteChunks, CNKI_REWRITE, reviewEntries, reviewMarkdown, rewriteMode } from '../src/components/word/cnkiRewrite.mjs';

const rewrite = {
  before: '📚历经三轮测试。历经四轮讨论。',
  after: '📚历经三轮测试。经过四轮讨论。',
  edits: [{ start: 8, before: '历经', after: '经过', reason: '交代过程' }],
};

test('Word-only mode uses the server identifier', () => {
  assert.equal(CNKI_REWRITE, 'cnki_rewrite');
  assert.equal(rewriteMode.id, CNKI_REWRITE);
  assert.equal(rewriteMode.title, '知网降重');
});

test('second identical word after an astral character uses code point offsets', () => {
  const parts = rewriteChunks({ rewrite, current_text: rewrite.after });
  assert.equal(parts[0].before, '📚历经三轮测试。');
  assert.equal(parts[1].reason, '交代过程');
  assert.equal(parts.map(p => p.before).join(''), rewrite.before);
  assert.equal(parts.map(p => p.after).join(''), rewrite.after);
});

test('edits of different lengths and adjacent source spans', () => {
  const record = {
    before: '甲乙丙丁', after: '壹贰叁丁',
    edits: [{ start: 0, before: '甲', after: '壹贰' }, { start: 1, before: '乙丙', after: '叁' }],
  };
  const parts = rewriteChunks({ rewrite: record, current_text: record.after });
  assert.equal(parts.map(p => p.before).join(''), record.before);
  assert.equal(parts.map(p => p.after).join(''), record.after);
});

test('manual edits, restored text and obsolete offsets cannot display stale reasons', () => {
  assert.equal(rewriteChunks(null), null);
  assert.equal(rewriteChunks({ rewrite, current_text: rewrite.before }), null);
  assert.equal(rewriteChunks({ rewrite, current_text: '作者改过的文字' }), null);
  const old = { ...rewrite, edits: [{ ...rewrite.edits[0], start: 1 }] };
  assert.equal(rewriteChunks({ rewrite: old, current_text: rewrite.after }), null);
  const overlapping = { ...rewrite, edits: [...rewrite.edits, ...rewrite.edits] };
  assert.equal(rewriteChunks({ rewrite: overlapping, current_text: rewrite.after }), null);
});

test('review index includes unchanged sentences and marks stale records without changing edit counts', () => {
  const comment = { id: 'p7_s0', current_text: '有待核实。', needs_mod: false,
    review: { text: '有待核实。', note: '请核对两项指标。', reverted: [] } };
  const old = { id: 'p7_s1', current_text: '人工调整。', needs_mod: true,
    review: { text: '历经三轮测试。', note: null, reverted: [{ id: 5, before: '历经', after: '经过' }] } };
  const session = { processing_mode: CNKI_REWRITE, ai_review: true,
    paragraphs: [{ index: 7, sentences: [comment, old, { id: 'p7_s2', current_text: '无批注。' }] }] };
  assert.deepEqual(reviewEntries(session), [
    { sentence: comment, paragraph: 8, stale: false }, { sentence: old, paragraph: 8, stale: true },
  ]);
  assert.equal(comment.needs_mod, false);
  assert.match(reviewMarkdown(session), /批注　请核对两项指标。/);
  assert.match(reviewMarkdown(session), /记录对应旧稿/);
  assert.match(reviewMarkdown(session), /已撤销替换　历经 → 经过/);
  assert.equal(reviewMarkdown({ ...session, ai_review: false }), '');
  assert.equal(reviewMarkdown({ ...session, processing_mode: 'paper_polish' }), '');
});

test('review export treats model text and multi-line source as literal Markdown', () => {
  const text = '原稿\n# 自带标题';
  const review = { text, note: '![link](https://example.test/x)', reverted: [] };
  const md = reviewMarkdown({ processing_mode: CNKI_REWRITE, ai_review: true,
    paragraphs: [{ index: 0, sentences: [{ current_text: text, review }] }] });
  assert.match(md, /\n    # 自带标题\n    批注　!\[link\]/);
});

test('one-upload method must match the new server flags before confirmation', () => {
  const local = { processing_mode: CNKI_REWRITE };
  const reviewed = { ...local, ai_review: true };
  const context = { ...local, ai_rewrite: true };
  assert.deepEqual(rewriteMethods.map(m => m.id), ['local', 'review', 'context']);
  for (const [id, snapshot] of [['local', local], ['review', reviewed], ['context', context]]) {
    assert.equal(matchesRewriteMethod(id, snapshot), true);
    for (const method of rewriteMethods.filter(m => m.id !== id)) {
      assert.equal(matchesRewriteMethod(method.id, snapshot), false);
    }
    assert.equal(matchesRewriteMethod(id, { ...context, ai_review: true }), false);
    assert.equal(matchesRewriteMethod(id, { ...snapshot, processing_mode: 'paper_polish' }), false);
  }
  assert.equal(hasReview(context), true);
  assert.equal(hasReview(local), false);
});

test('context decisions keep review anchors and delete-only edits in the comparison', () => {
  const change = { origin: 'ai', before: '📕先先记录。', after: '📕先记录。',
    edits: [{ start: 2, before: '先', after: '', reason: 'AI 结合上下文改写' }] };
  const sentence = { id: 'p1_s0', current_text: change.after, rewrite: change,
    review: { text: change.after, reverted: [], note: '请核对记录人。' } };
  const data = { processing_mode: CNKI_REWRITE, ai_rewrite: true, ai_review: false,
    paragraphs: [{ index: 1, sentences: [sentence] }] };
  assert.equal(reviewEntries(data).length, 1);
  assert.match(reviewMarkdown(data), /AI 上下文改写批注/);
  const parts = rewriteChunks(sentence);
  assert.equal(parts.map(p => p.before).join(''), change.before);
  assert.equal(parts.map(p => p.after).join(''), change.after);
});
