import React from 'react';
import { CheckCircle, FileText, Pencil, Undo2 } from 'lucide-react';
import SentenceHistoryPanel from './SentenceHistoryPanel';
import { hasReview, reviewEntries, rewriteChunks } from './cnkiRewrite.mjs';

function ReviewSummary({ session, busy, onSelect, onExport }) {
  const entries = React.useMemo(() => reviewEntries(session), [session]);
  const stats = session.rewrite_summary || {};
  const total = session.total_to_process || 0;
  const reviewed = stats.reviewed || 0;
  const live = entries.filter(entry => !entry.stale).length;
  return (
    <section className="space-y-2 rounded-xl border border-amber-200 bg-amber-50/60 p-3 text-amber-950">
      {session.ai_rewrite ? (
        <>
          <h4 className="font-semibold">AI 上下文改写 · 已通过校验 {reviewed} / {total} 句段</h4>
          <p>AI 改写 {stats.ai_changed || 0} 句，本地规则修改 {stats.local_changed || 0} 句。共有 {stats.notes || 0} 条批注。</p>
          {stats.rejected > 0 && <p role="alert">{stats.rejected} 段未通过校验，已保留整段原文。展开记录可查看原因。</p>}
          {stats.skipped > 0 && <p role="alert">{stats.skipped} 段超过模型处理范围，仅使用本地规则。</p>}
          {stats.model_failed > 0 && <p role="alert">{stats.model_failed} 批模型请求未完成或返回格式异常，已沿用本地结果。</p>}
          <p>校验无法确认语义完全一致，请核对专业含义和数据口径。</p>
        </>
      ) : (
        <>
          <h4 className="font-semibold">AI 通读复核 · 已复核 {reviewed} / {total} 句段</h4>
          <p>本地拟替换 {(stats.edits || 0) + (stats.reverted || 0)} 处，撤销 {stats.reverted || 0} 处，保留 {stats.edits || 0} 处。另有 {stats.notes || 0} 条批注。</p>
          {reviewed < total && <p role="alert" className="text-amber-800">
            {stats.model_failed > 0 && `${stats.model_failed} 批复核失败。`}未完成复核的句段保留本地处理结果。
          </p>}
        </>
      )}
      {entries.length > 0 && (
        <details>
          <summary className="cursor-pointer font-medium">查看复核记录（{entries.length} 句）</summary>
          <div className="mt-1 max-h-44 divide-y divide-amber-200/70 overflow-y-auto">
            {entries.map(({ sentence: s, paragraph, stale }) => (
              <button type="button" key={s.id} onClick={() => onSelect(s.id)} disabled={busy}
                className="block w-full rounded px-1.5 py-2 text-left hover:bg-amber-100 disabled:opacity-50">
                <span className="block font-medium">第 {paragraph} 段 · {s.review.note ? '批注' : '撤销替换'}{stale && ' · 旧稿'}</span>
                <span className="block truncate">{s.review.note || s.review.text}</span>
              </button>
            ))}
          </div>
        </details>
      )}
      {live > 0 && <button type="button" onClick={onExport} disabled={busy}
        className="rounded-lg border border-amber-200 bg-white px-2.5 py-1.5 font-medium text-amber-900 hover:bg-amber-100 disabled:opacity-50">
        导出带批注 Word（{live} 句）
      </button>}
      {live < entries.length && <p>有 {entries.length - live} 句在复核后发生变动，旧记录仅供查看，不随 Word 导出。</p>}
    </section>
  );
}

function SentenceReview({ sentence }) {
  const { text, note, reverted } = sentence.review;
  return (
    <aside className="space-y-1 break-words rounded-xl bg-amber-50 p-3 text-sm leading-6 text-amber-950">
      <h4 className="text-xs font-semibold">本句复核记录</h4>
      {text !== sentence.current_text && <p className="text-xs">正文已变动，以下记录对应旧稿。复核时的文字为“{text}”。</p>}
      {reverted.map(edit => <p key={edit.id}>已撤销“{edit.before} → {edit.after}”这处替换。</p>)}
      {note && <p>批注　{note}</p>}
    </aside>
  );
}

function Summary({ session, busy, onSelect, onExport }) {
  const stats = session.rewrite_summary || {};
  const warnings = [];
  if (stats.excluded) warnings.push(`保留了 ${stats.excluded} 个参考文献、图注或含复杂格式的段落。`);
  if (stats.unsafe) warnings.push(`${stats.unsafe} 个段落因长度、引号或字符异常保留原样。`);
  if (stats.concurrent) warnings.push(`已保留处理期间手动编辑的 ${stats.concurrent} 个段落。`);
  if (!hasReview(session) && stats.model_failed) warnings.push(`${stats.model_failed} 个段落已保留本地结果。`);
  if (!session.ai_rewrite && stats.rejected) warnings.push(`已忽略 ${stats.rejected} 处未通过校验的模型修改。`);
  return (
    <div className="space-y-2 text-xs leading-relaxed">
      <div className="rounded-xl bg-blue-50 p-3 text-blue-900">
        <p className="flex items-center gap-1.5 font-semibold">
          <CheckCircle size={15} />本次自动改写 {stats.changed || 0} 句，共 {stats.edits || 0} 处
        </p>
        <p className="mt-1">{session.need_mod_count > 0 && '点击标绿的句子或按 J / K 翻阅。'}{hasReview(session) && (stats.notes || stats.reverted) > 0 && '琥珀色下划线表示有复核记录。'}划选正文可{session.locked ? '标记待复查' : '手动修改或标记待复查'}。</p>
      </div>
      {hasReview(session) && <ReviewSummary session={session} busy={busy} onSelect={onSelect} onExport={onExport} />}
      {stats.edition_conflicts?.map(title => (
        <p key={title} className="rounded-lg bg-amber-50 p-2.5 text-amber-900" role="alert">
          原文中{title}同时出现了上册和下册，已保留两处原文，请核对册次。
        </p>
      ))}
      {warnings.length > 0 && <p className="rounded-lg bg-amber-50 p-2.5 text-amber-900">{warnings.join('')}</p>}
    </div>
  );
}

function RevisionText({ chunks, side }) {
  const original = side === 'before';
  return (
    <section className="rounded-xl border border-gray-200 bg-white p-3.5">
      <h4 className={original ? 'mb-2 text-xs font-semibold text-rose-700' : 'mb-2 text-xs font-semibold text-emerald-700'}>
        {original ? '修改前' : '修改后 · 已保存'}
      </h4>
      <p className="whitespace-pre-wrap break-words text-[15px] leading-7 text-gray-800">
        {chunks.map((part, i) => part.before === part.after ? part[side] : (
          <mark key={i} title={part.reason} className={original
            ? 'rounded-sm bg-rose-100 text-rose-900 line-through decoration-rose-400'
            : 'rounded-sm bg-emerald-100 font-medium text-emerald-900'}>{part[side]}</mark>
        ))}
      </p>
    </section>
  );
}

export default function RewriteComparison({ session, sentence, readOnlyLayout, diff, editing, text, onText, onToggle, onSave,
  onRestore, busy, onChanged, onSelectReview, onExportReview }) {
  if (session.status !== 'completed') {
    return <p className="p-5 text-sm text-gray-600">{session.status === 'failed'
      ? '改写未完成，原文仍保留。' : '正在逐段检查，完成后会在这里显示修改前后的文字。'}</p>;
  }
  const exact = rewriteChunks(sentence);
  const chunks = exact || (sentence && diff(sentence.original_text, sentence.current_text).map(chunk => ({
    before: chunk.type === 'added' ? '' : chunk.text,
    after: chunk.type === 'removed' ? '' : chunk.text,
  })));
  const disabled = session.locked || busy || readOnlyLayout;
  return (
    <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 custom-scrollbar">
      <Summary session={session} busy={busy || editing} onSelect={onSelectReview} onExport={onExportReview} />
      {!sentence ? (
        <div className="px-3 py-10 text-center text-sm leading-6 text-gray-500">
          <FileText size={28} className="mx-auto mb-2 text-gray-400" />
          {session.need_mod_count ? '选择一处修改，查看修改前后的文字。' : '本次保留了原文。'}
        </div>
      ) : (
        <>
          {hasReview(session) && sentence.review && <SentenceReview sentence={sentence} />}
          {sentence.original_text !== sentence.current_text ? (
            <>
              {session.ai_rewrite && exact && <p className="text-xs font-medium text-gray-600">
                本句改写来源 · {sentence.rewrite.origin === 'ai' ? 'AI 上下文改写' : '本地规则'}
              </p>}
              <RevisionText chunks={chunks} side="before" />
              <RevisionText chunks={chunks} side="after" />
              {exact && (
                <details className="text-xs text-gray-600">
                  <summary className="cursor-pointer font-medium text-gray-700">查看 {sentence.rewrite.edits.length} 处修改依据</summary>
                  <ul className="mt-1.5 divide-y divide-gray-100">
                    {sentence.rewrite.edits.map(edit => (
                      <li key={edit.start} className="flex flex-wrap justify-between gap-1 py-2 leading-5">
                        <span className="break-all">{edit.before} → {edit.after}</span>
                        <span className="text-gray-500">{edit.reason}</span>
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </>
          ) : (
            <section className="rounded-xl bg-gray-50 p-3 text-sm leading-6">
              <h4 className="mb-1 text-xs font-semibold text-gray-600">{sentence.rewrite ? '已还原为原文' : '当前原文'}</h4>
              <p className="whitespace-pre-wrap break-words">{sentence.original_text}</p>
              {sentence.rewrite && <p className="mt-2 text-xs text-gray-500">可从修改历史再次采用改稿。</p>}
            </section>
          )}
          {readOnlyLayout && <p className="text-sm text-amber-800">此处有复杂格式，请在 Word 中编辑后再导入。</p>}
          {editing && !disabled && (
            <textarea autoFocus aria-label="编辑当前句" rows={5} value={text} onChange={e => onText(e.target.value)}
              className="w-full rounded-xl border border-blue-300 p-3 text-sm leading-6" />
          )}
          <div className="flex flex-wrap gap-2 text-sm">
            {editing && !session.locked && <button onClick={onSave}
              disabled={disabled || !text.trim() || text === sentence.current_text}
              className="rounded-lg bg-ios-blue px-3 py-2 text-white disabled:opacity-40">保存修改</button>}
            <button type="button" onClick={onToggle} disabled={disabled}
              className="flex items-center gap-1.5 rounded-lg bg-blue-50 px-3 py-2 text-blue-700 disabled:opacity-40">
              <Pencil size={14} />{editing ? '取消编辑' : '手动编辑'}
            </button>
            {sentence.is_applied && !editing && <button type="button" onClick={onRestore} disabled={disabled}
              className="flex items-center gap-1.5 rounded-lg bg-gray-100 px-3 py-2 text-gray-700 disabled:opacity-40">
              <Undo2 size={14} />还原为原文
            </button>}
          </div>
          <SentenceHistoryPanel locked={disabled || editing} sessionId={session.session_id}
            sentenceId={sentence.id} revision={session.revision} onChanged={onChanged} />
        </>
      )}
    </div>
  );
}
