import React from 'react';
import { CheckCircle, FileText, Pencil, Undo2 } from 'lucide-react';
import SentenceHistoryPanel from './SentenceHistoryPanel';
import { hasReview, reviewEntries, rewriteChunks, rewriteCoverage } from './cnkiRewrite.mjs';

function Coverage({ session, busy, onSelect }) {
  const data = React.useMemo(() => rewriteCoverage(session), [session]);
  const [view, setView] = React.useState('');
  const [limit, setLimit] = React.useState(30);
  if (!data || session.notes_only || (!data.total && !data.skipped.length)) return null;
  const partial = session.scope_recorded === 'partial';
  const filters = [
    ['whole', '整段未改', data.whole, '段'],
    ['partial', partial ? '范围内未改' : '其余未改句', data.partial, '句'],
    ['skipped', '跳过', data.skipped, '句'],
  ].filter(([, , items]) => items.length);
  const active = filters.find(([id]) => id === view);
  const select = ({ sentence, paragraph }) => (
    <button type="button" key={sentence.id} disabled={busy}
      onClick={() => { onSelect(sentence.id); setView(''); }}
      className="block w-full truncate rounded px-2 py-1.5 text-left hover:bg-blue-100 disabled:opacity-50">
      <span className="mr-2 font-semibold">第 {paragraph} 段</span>
      {sentence.rewrite_scope === 'unsafe' && '格式或字符异常 · '}
      {sentence.rewrite_scope === 'concurrent' && '已由作者编辑 · '}
      {sentence.current_text}
    </button>
  );
  return (
    <div className="mt-2 border-t border-blue-200/70 pt-2">
      <p className="flex items-center justify-between gap-2 font-medium">
        <span>{partial ? '本次选定范围' : '全文修改覆盖'}</span>
        <span className="tabular-nums">已改 {data.changed} / {data.total} 句段</span>
      </p>
      <div className="my-1.5 h-1.5 overflow-hidden rounded-full bg-blue-100" aria-hidden="true">
        <div className="h-full rounded-full bg-ios-blue" style={{ width: (100 * data.changed / (data.total || 1)) + '%' }} />
      </div>
      <p>按当前文字与本次输入对比，含标题。只反映修改范围，不代表检测分数。</p>
      {session.scope_recorded === 'legacy' && <p>按旧版原文重建范围，未记录逐句检查状态。</p>}
      {filters.length > 0 && <div className="mt-2 flex flex-wrap gap-1">
        {filters.map(([id, name, items, unit]) => (
          <button key={id} type="button" aria-pressed={active?.[0] === id}
            className="rounded-md border border-blue-200 bg-white px-2 py-1 font-medium aria-pressed:bg-blue-700 aria-pressed:text-white"
            onClick={() => { setView(view === id ? '' : id); setLimit(30); }}>
            {name} {items.length} {unit}
          </button>
        ))}
      </div>}
      {active && <div className="mt-1 max-h-44 overflow-y-auto rounded-lg bg-white/80">
        {active[2].slice(0, limit).map(entry => entry.count > 1 ? (
          <details key={entry.sentence.id}>
            <summary className="cursor-pointer truncate px-2 py-1.5 font-medium">
              第 {entry.paragraph} 段 · {entry.count} 句　{entry.sentence.current_text}
            </summary>
            <div className="ml-2 border-l border-blue-200">{entry.entries.map(select)}</div>
          </details>
        ) : select(entry))}
        {active[2].length > limit && <button type="button" className="w-full p-1.5 font-medium"
          onClick={() => setLimit(n => n + 30)}>加载更多</button>}
      </div>}
    </div>
  );
}

function ReviewSummary({ session, busy, onSelect, onExport }) {
  const entries = React.useMemo(() => reviewEntries(session), [session]);
  const stats = session.rewrite_summary || {};
  const total = session.total_to_process || 0;
  const reviewed = stats.reviewed || 0;
  const live = entries.filter(entry => !entry.stale).length;
  const pending = entries.filter(({ sentence: s, stale }) => !stale && s.review.alternative);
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
          <h4 className="font-semibold">{session.notes_only ? '仅加批注' : 'AI 通读复核'} · 已复核 {reviewed} / {total} 句段</h4>
          {session.notes_only ? <p>已添加 {stats.notes || 0} 条批注，复核未修改正文。</p>
            : <p>本地拟替换 {(stats.edits || 0) + (stats.reverted || 0)} 处，撤销 {stats.reverted || 0} 处，保留 {stats.edits || 0} 处。另有 {stats.notes || 0} 条批注。</p>}
          {stats.ignored_vetoes > 0 && <p>未采纳 {stats.ignored_vetoes} 个缺少可核实依据的回退请求。</p>}
          {pending.length === 1 && <button type="button" disabled={busy}
            className="rounded-md border border-amber-300 bg-white px-2 py-1 font-medium"
            onClick={() => onSelect(pending[0].sentence.id)}>查看待确认的替代表达（{pending.length} 句）</button>}
          {pending.length > 1 && <details>
            <summary className="cursor-pointer font-medium">查看待确认的替代表达（{pending.length} 句）</summary>
            <div className="mt-1 max-h-40 overflow-auto">
              {pending.map(({ sentence: s, paragraph }) => <button key={s.id} type="button" disabled={busy}
                onClick={() => onSelect(s.id)}
                className="block w-full truncate rounded px-2 py-1.5 text-left hover:bg-amber-100 disabled:opacity-50">
                第 {paragraph} 段　{s.review.alternative.text}
              </button>)}
            </div>
          </details>}
          {reviewed < total && <p role="alert" className="text-amber-800">
            {stats.model_failed > 0 && `${stats.model_failed} 批复核失败。`}{session.notes_only ? '未复核的句段保持原样。' : '未完成复核的句段保留本地处理结果。'}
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
                <span className="block font-medium">第 {paragraph} 段 · {s.review.note ? '批注' : '撤销替换'}{!stale && s.review.alternative && ' · 有待确认表达'}{stale && ' · 旧稿'}</span>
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

function SentenceReview({ sentence, disabled, onUse }) {
  const { text, note, reverted, alternative } = sentence.review;
  const stale = text !== sentence.current_text;
  return (
    <aside className="space-y-1 break-words rounded-xl bg-amber-50 p-3 text-sm leading-6 text-amber-950">
      <h4 className="text-xs font-semibold">本句复核记录</h4>
      {text !== sentence.current_text && <p className="text-xs">正文已变动，以下记录对应旧稿。复核时的文字为“{text}”。</p>}
      {(reverted || []).map(edit => <div key={edit.id}>
        <p>已撤销“{edit.before} → {edit.after}”这处替换。{edit.reason}</p>
        {edit.evidence && <p className="text-xs leading-5 text-amber-800">撤销前的文字　{edit.evidence}</p>}
      </div>)}
      {note && <p>批注　{note}</p>}
      {alternative && !stale && <div className="mt-2 rounded-lg border border-amber-200 bg-white p-2.5">
        <h5 className="font-medium">替代表达 · 未保存</h5>
        <p className="whitespace-pre-wrap">{alternative.text}</p>
        <button type="button" onClick={() => onUse(alternative.text)} disabled={disabled}
          className="mt-2 rounded-md bg-amber-800 px-2.5 py-1 text-xs text-white disabled:opacity-40">载入编辑框</button>
        <p className="mt-1 text-xs">核对后点击“保存修改”才会写入正文。</p>
      </div>}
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
          <CheckCircle size={15} />{session.notes_only ? '本次仅做校对' : `本次自动改写 ${stats.changed || 0} 句，共 ${stats.edits || 0} 处`}
        </p>
        <p className="mt-1">{session.need_mod_count > 0 && '点击标绿的句子或按 J / K 翻阅。'}{hasReview(session) && (stats.notes || stats.reverted) > 0 && '琥珀色下划线表示有复核记录。'}划选正文可{session.locked ? '标记待复查' : '手动修改或标记待复查'}。</p>
        <Coverage session={session} busy={busy} onSelect={onSelect} />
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
          {hasReview(session) && sentence.review && <SentenceReview sentence={sentence}
            disabled={disabled || editing} onUse={value => { onToggle(); onText(value); }} />}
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
