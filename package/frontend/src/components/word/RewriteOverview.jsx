import React from 'react';
import { hasReview, rewriteCoverage } from './cnkiRewrite.mjs';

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
    <div className="rounded-xl bg-blue-50 p-3 text-[13px] text-blue-950">
      <p className="flex items-center justify-between gap-2 font-medium">
        <span>{partial ? '本次选定范围' : '全文修改覆盖'}</span>
        <span className="tabular-nums">已改 {data.changed} / {data.total} 句段</span>
      </p>
      <div className="my-1.5 h-1.5 overflow-hidden rounded-full bg-blue-100" aria-hidden="true">
        <div className="h-full rounded-full bg-ios-blue" style={{ width: (100 * data.changed / (data.total || 1)) + '%' }} />
      </div>
      <p>与本次输入对比，含标题。修改数量无法预测检测分数。</p>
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

function ReviewDetails({ session }) {
  const stats = session.rewrite_summary || {};
  const total = session.total_to_process || 0;
  const reviewed = stats.reviewed || 0;
  const context = session.ai_rewrite;
  const method = context ? 'AI 上下文改写' : session.notes_only ? '仅加批注' : 'AI 通读复核';
  return (
    <section className="space-y-1.5 border-t border-gray-200 pt-4">
      <h4 className="font-semibold text-gray-900">{method}</h4>
      <p>{context ? '已通过校验' : '已复核'} {reviewed} / {total} 句段。</p>
      {context ? (
        <p>AI 改写 {stats.ai_changed || 0} 句，本地规则修改 {stats.local_changed || 0} 句。请核对专业含义和数据口径。</p>
      ) : !session.notes_only && (
        <p>本地规则拟修改 {(stats.edits || 0) + (stats.reverted || 0)} 处，复核后撤销 {stats.reverted || 0} 处，保留 {stats.edits || 0} 处。</p>
      )}
      {stats.ignored_vetoes > 0 && <p>另有 {stats.ignored_vetoes} 处撤销建议缺少依据，仍保留改稿。</p>}
      {stats.model_failed > 0 && <p role="alert" className="text-amber-800">{stats.model_failed} 批模型请求未完成或返回格式异常。</p>}
      {context && stats.rejected > 0 && <p role="alert" className="text-amber-800">{stats.rejected} 段未通过校验，已保留整段原文。</p>}
      {context && stats.skipped > 0 && <p role="alert" className="text-amber-800">{stats.skipped} 段超过模型处理范围，仅使用本地规则。</p>}
      {!context && reviewed < total && <p role="alert" className="text-amber-800">
        {session.notes_only ? '未复核的句段保持原样。' : '未完成复核的句段保留本地处理结果。'}
      </p>}
    </section>
  );
}

export default function RewriteOverview({ session, index, busy, onSelect }) {
  const stats = session.rewrite_summary || {};
  const warnings = [];
  if (stats.excluded) warnings.push(`保留了 ${stats.excluded} 个参考文献、图注或含复杂格式的段落。`);
  if (stats.unsafe) warnings.push(`${stats.unsafe} 个段落因长度、引号或字符异常保留原样。`);
  if (stats.concurrent) warnings.push(`已保留处理期间手动编辑的 ${stats.concurrent} 个段落。`);
  if (!hasReview(session) && stats.model_failed) warnings.push(`${stats.model_failed} 个段落已保留本地结果。`);
  if (!session.ai_rewrite && stats.rejected) warnings.push(`已忽略 ${stats.rejected} 处未通过校验的模型修改。`);
  return (
    <div className="space-y-4 text-sm leading-6 text-gray-700">
      <section className="space-y-1.5">
        <h4 className="font-semibold text-gray-900">
          {session.notes_only ? '本次校对仅加批注，未自动改写正文' : `本次自动改写 ${stats.changed || 0} 句，共 ${stats.edits || 0} 处`}
        </h4>
        {hasReview(session) && <p>{index.live.length ? `当前有 ${index.live.length} 句带批注。` : '当前正文没有批注。'}
          {index.live.length < index.reviews.length && `另有 ${index.reviews.length - index.live.length} 条旧稿批注，只供查看，不随 Word 导出。`}
        </p>}
        {(stats.edition_conflicts || []).map(title => (
          <p key={title} className="rounded-lg bg-amber-50 px-3 py-2 text-amber-900">
            原文中{title}同时出现了上册和下册，请核对册次。
          </p>
        ))}
      </section>
      <Coverage session={session} busy={busy} onSelect={onSelect} />
      {hasReview(session) && <ReviewDetails session={session} />}
      {warnings.length > 0 && <ul className="space-y-1 border-t border-gray-200 pt-3 text-[13px]">
        {warnings.map(message => <li key={message}>{message}</li>)}
      </ul>}
      <p className="text-xs text-gray-500">划选正文可{session.locked ? '标记待复查' : '手动修改或标记待复查'}。</p>
    </div>
  );
}
