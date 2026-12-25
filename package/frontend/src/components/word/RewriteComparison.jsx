import React from 'react';
import { AlertCircle, ChevronDown, ChevronLeft, ChevronRight, Download, List, MessageSquare, Pencil, Undo2 } from 'lucide-react';
import SentenceHistoryPanel from './SentenceHistoryPanel';
import RewriteOverview from './RewriteOverview';
import { hasReview, reviewNoteParts, rewriteChunks } from './cnkiRewrite.mjs';

function Navigation({ session, index, navigation, paragraph, disabled, onSelect }) {
  const { view, previous, next, position, total, reviewId, changeId } = navigation;
  const stats = session.rewrite_summary || {};
  const incomplete = stats.model_failed || stats.rejected || stats.skipped ||
    (hasReview(session) && stats.reviewed < session.total_to_process);
  const tabs = [
    { id: 'reviews', label: '批注', count: index.reviews.length, target: reviewId },
    { id: 'changes', label: '修改对比', count: index.changes.length, target: changeId },
    { id: 'overview', label: '全文概览' },
  ].filter(tab => tab.count !== 0);
  const review = view === 'reviews';
  const unit = review ? '条批注' : '处修改';
  return (
    <header className="shrink-0 bg-white">
      <div role="group" aria-label="查看文档结果" className="flex border-b border-gray-200">
        {tabs.map(tab => (
          <button key={tab.id} type="button" disabled={disabled}
            aria-pressed={(view === 'list' ? 'reviews' : view) === tab.id}
            onClick={() => onSelect(tab.target, tab.id)}
            className="flex min-w-0 flex-1 items-center justify-center gap-1 whitespace-nowrap border-b-2 border-transparent py-3 text-[13px] font-medium text-gray-600 hover:bg-gray-50 disabled:opacity-50 aria-pressed:border-ios-blue aria-pressed:font-semibold aria-pressed:text-blue-700 sm:gap-1.5 sm:text-sm">
            {tab.label}
            {tab.count > 0 && <span className="text-xs tabular-nums">{tab.count} {tab.id === 'reviews' ? '条' : '句'}</span>}
          </button>
        ))}
      </div>
      {Boolean(incomplete) && view !== 'overview' && <button type="button" disabled={disabled}
        onClick={() => onSelect(null, 'overview')}
        className="flex w-full items-center gap-1.5 bg-amber-50 px-4 py-2 text-left text-xs text-amber-900">
        <AlertCircle size={14} />部分内容未完成处理，查看详情<ChevronRight size={14} />
      </button>}
      {total > 0 && <div className="flex items-center justify-between gap-1 border-b border-gray-100 px-3 py-1.5 text-[13px] sm:px-4">
        {review ? <button type="button" className="flex items-center gap-1 py-1.5 text-blue-700 hover:underline disabled:opacity-50"
          disabled={disabled} onClick={() => onSelect(null, 'list')}><List size={15} />批注目录</button>
          : <span className="text-gray-600">第 {paragraph} 段</span>}
        <div className="flex items-center gap-1">
          <button type="button" title={'上一' + unit + ' (K)'} aria-label={'上一' + unit}
            disabled={disabled || !previous} onClick={() => onSelect(previous, view)}
            className="flex items-center rounded-lg px-1 py-2 text-gray-700 hover:bg-gray-100 disabled:opacity-35">
            <ChevronLeft size={15} />{review ? '上一条' : '上一句'}
          </button>
          <span aria-live="polite" aria-atomic="true" className="px-1 font-medium tabular-nums text-gray-900">{position + 1} / {total}</span>
          <button type="button" title={'下一' + unit + ' (J)'} aria-label={'下一' + unit}
            disabled={disabled || !next} onClick={() => onSelect(next, view)}
            className="flex items-center rounded-lg px-1 py-2 text-gray-700 hover:bg-gray-100 disabled:opacity-35">
            {review ? '下一条' : '下一句'}<ChevronRight size={15} />
          </button>
        </div>
      </div>}
    </header>
  );
}

function ReviewList({ index, sentence, session, onSelect }) {
  const pending = index.live.filter(entry => entry.sentence.review.alternative);
  return (
    <section>
      <div className="flex items-center justify-between pb-3">
        <h3 className="text-sm font-semibold">批注目录</h3>
        <button type="button" onClick={() => onSelect(sentence.id, 'reviews')} className="text-[13px] text-blue-700">返回当前批注</button>
      </div>
      {pending.length > 0 && <button type="button" className="mb-2 rounded-md bg-amber-50 px-2 py-1.5 text-[13px] font-medium text-amber-900"
        onClick={() => onSelect(pending[0].sentence.id, 'reviews')}>查看待确认的替代表达（{pending.length} 句）</button>}
      <ol className="divide-y divide-gray-100">
        {index.reviews.map(({ sentence: item, paragraph, stale }) => (
          <li key={item.id}>
            <button type="button" aria-current={item.id === sentence.id ? 'true' : undefined}
              onClick={() => onSelect(item.id, 'reviews')}
              className="block w-full rounded-lg px-3 py-3 text-left hover:bg-gray-50 aria-[current=true]:bg-blue-50">
              <span className="mb-1 flex items-center justify-between gap-2 text-xs font-semibold text-gray-600">
                第 {paragraph} 段
                {stale ? <span>旧稿</span> : item.review.alternative && <span className="text-amber-700">待确认的替代表达</span>}
              </span>
              <span className="line-clamp-2 break-words text-sm leading-6 text-gray-900">
                {item.review.note ? reviewNoteParts(item.review.note, session.paragraphs).map(part =>
                  typeof part === 'string' ? part : '（第 ' + part.paragraph + ' 段）').join('')
                  : item.review.reverted[0].reason || '已撤销替换'}
              </span>
            </button>
          </li>
        ))}
      </ol>
    </section>
  );
}

function Note({ note, paragraphs }) {
  const [reference, setReference] = React.useState(null);
  const parts = reviewNoteParts(note, paragraphs);
  const target = parts[reference];
  return (
    <>
      <p>{parts.map((part, i) => typeof part === 'string' ? part : (
        <button key={i} type="button" className="mx-0.5 inline-flex items-center rounded bg-blue-50 px-1 align-baseline text-sm font-medium text-blue-700 hover:bg-blue-100"
          aria-expanded={reference === i} onClick={() => setReference(reference === i ? null : i)}>
          第 {part.paragraph} 段<ChevronDown size={14} className={reference === i ? 'rotate-180' : ''} />
        </button>
      ))}</p>
      {target && <blockquote className="mt-2 rounded-lg bg-white/80 p-2.5 text-[13px] leading-6 text-gray-700">
        <span className="block font-medium text-amber-800">第 {target.paragraph} 段正文</span>{target.text}
      </blockquote>}
    </>
  );
}

function SentenceReview({ sentence, paragraph, paragraphs, disabled, onUse }) {
  const { text, note, reverted, alternative } = sentence.review;
  const stale = text !== sentence.current_text;
  const title = stale ? '旧稿批注' : note ? 'AI 批注 · 请核对' : '已撤销替换';
  return (
    <aside aria-label="本句批注" className="space-y-2 break-words rounded-xl border border-amber-200 bg-amber-50/70 p-3.5 text-[15px] leading-7 text-gray-900">
      <h4 className="flex items-center gap-1.5 text-sm font-semibold text-amber-900">
        <MessageSquare size={16} />{title}<span className="ml-auto text-xs font-medium text-amber-800">第 {paragraph} 段</span>
      </h4>
      {stale && <p className="text-[13px] leading-5 text-amber-900">正文已更新。这条批注只适用于旧稿，不随 Word 导出。</p>}
      {note && <Note note={note} paragraphs={paragraphs} />}
      {(reverted || []).map(edit => <div key={edit.id} className="text-sm leading-6">
        <p>已保留“{edit.before}”，撤销了“{edit.after}”。{edit.reason}</p>
        {edit.evidence && <details className="mt-1 text-[13px] text-amber-900">
          <summary className="cursor-pointer">查看撤销前的文字</summary>{edit.evidence}
        </details>}
      </div>)}
      {stale && <details className="text-[13px] leading-6">
        <summary className="cursor-pointer text-amber-900">查看批注时的原句</summary>{text}
      </details>}
      {alternative && !stale && <div className="rounded-lg bg-white p-2.5 text-sm leading-6">
        <h5 className="font-medium">替代表达 · 未保存</h5>
        <p className="whitespace-pre-wrap">{alternative.text}</p>
        <button type="button" onClick={() => onUse(alternative.text)} disabled={disabled}
          className="mt-2 rounded-md bg-amber-800 px-2.5 py-1 text-xs text-white disabled:opacity-40">载入编辑框</button>
        <p className="mt-1 text-xs text-gray-600">点击“保存修改”才会写入正文。</p>
      </div>}
    </aside>
  );
}

function RevisionText({ chunks, original }) {
  const side = original ? 'before' : 'after';
  return (
    <section>
      <h4 className={original ? 'mb-1.5 text-[13px] font-semibold text-gray-600' : 'mb-1.5 text-[13px] font-semibold text-emerald-800'}>
        {original ? '修改前' : '修改后 · 已保存'}
      </h4>
      <p className="whitespace-pre-wrap break-words text-[15px] leading-7 text-gray-800">
        {chunks.map((part, i) => part.before === part.after ? part[side] : part[side] && (
          <mark key={i} title={part.reason} className={original
            ? 'rounded-sm bg-rose-100 text-rose-900 line-through decoration-rose-400'
            : 'rounded-sm bg-emerald-100 font-medium text-emerald-900'}>{part[side]}</mark>
        ))}
      </p>
    </section>
  );
}

function SentenceDetails({ session, sentence, paragraph, readOnlyLayout, diff, editing, text, onText, onToggle, onSave,
  onRestore, busy, onChanged, navigation, onSelect }) {
  const review = navigation.view === 'reviews';
  const comparing = navigation.view === 'changes';
  const changed = sentence.original_text !== sentence.current_text;
  const exact = comparing && rewriteChunks(sentence);
  const chunks = comparing && (exact || diff(sentence.original_text, sentence.current_text).map(chunk => ({
    before: chunk.type === 'added' ? '' : chunk.text,
    after: chunk.type === 'removed' ? '' : chunk.text,
  })));
  const readOnly = session.locked || readOnlyLayout;
  const disabled = readOnly || busy;
  return (
    <div className="space-y-4">
      {review && <SentenceReview sentence={sentence} paragraph={paragraph} paragraphs={session.paragraphs}
        disabled={disabled || editing} onUse={value => { onToggle(); onText(value); }} />}
      {!review && !comparing && <div className="flex items-center justify-between text-[13px] text-gray-600">
        第 {paragraph} 段
        <button type="button" disabled={editing || busy} className="text-blue-700" onClick={() => onSelect(null, 'overview')}>返回全文概览</button>
      </div>}
      {comparing && sentence.review && hasReview(session) && <button type="button" disabled={busy || editing}
        className="flex items-center gap-1.5 rounded-lg bg-amber-50 px-2.5 py-1.5 text-[13px] font-medium text-amber-900 hover:bg-amber-100 disabled:opacity-50"
        onClick={() => onSelect(sentence.id, 'reviews')}>
        <MessageSquare size={14} />{sentence.review.text === sentence.current_text ? '查看本句批注' : '查看旧稿批注'}<ChevronRight size={14} />
      </button>}
      {editing ? (
        <label className="block text-[13px] font-medium text-gray-700">
          编辑本句
          <textarea autoFocus aria-label="编辑当前句" disabled={disabled} rows={6} value={text} onChange={e => onText(e.target.value)}
            className="mt-1.5 block w-full rounded-xl border border-blue-300 p-3 text-[15px] font-normal leading-7" />
        </label>
      ) : comparing ? (
        <>
          <RevisionText chunks={chunks} original />
          <div className="border-t border-gray-100 pt-3"><RevisionText chunks={chunks} /></div>
        </>
      ) : (
        <section>
          <div className="mb-1.5 flex items-center justify-between text-[13px]">
            <h4 className="font-semibold text-gray-700">{changed ? '当前正文 · 已修改' : sentence.rewrite ? '已还原为原文' : '当前正文 · 未修改'}</h4>
            {changed && <button type="button" onClick={() => onSelect(sentence.id, 'changes')} disabled={busy}
              className="flex items-center text-blue-700 hover:underline">查看修改对比<ChevronRight size={14} /></button>}
          </div>
          <p className="whitespace-pre-wrap break-words text-[15px] leading-7 text-gray-800">{sentence.current_text}</p>
          {!changed && sentence.rewrite && <p className="mt-2 text-xs text-gray-500">可从修改历史再次采用改稿。</p>}
        </section>
      )}
      {readOnlyLayout && <p className="text-sm text-amber-800">此处有复杂格式，请在 Word 中编辑后再导入。</p>}
      {(!readOnly || editing) && <div className="flex flex-wrap gap-2 text-sm">
        {editing && <button type="button" onClick={onSave}
          disabled={disabled || !text.trim() || text === sentence.current_text}
          className="rounded-lg bg-ios-blue px-3 py-2 text-white disabled:opacity-40">保存修改</button>}
        <button type="button" onClick={onToggle} disabled={busy}
          className="flex items-center gap-1.5 rounded-lg bg-blue-50 px-3 py-2 font-medium text-blue-700 hover:bg-blue-100 disabled:opacity-40">
          {!editing && <Pencil size={14} />}{editing ? '取消编辑' : '手动编辑'}
        </button>
        {sentence.is_applied && !editing && <button type="button" onClick={onRestore} disabled={busy}
          className="flex items-center gap-1.5 rounded-lg bg-gray-100 px-3 py-2 text-gray-700 hover:bg-gray-200 disabled:opacity-40">
          <Undo2 size={14} />还原为原文
        </button>}
      </div>}
      {exact && !editing && (
        <details className="text-[13px] text-gray-600">
          <summary className="cursor-pointer font-medium text-gray-700">查看 {sentence.rewrite.edits.length} 处修改依据</summary>
          {session.ai_rewrite && <p className="mt-2">{sentence.rewrite.origin === 'ai' ? 'AI 上下文改写' : '本地规则'}</p>}
          <ul className="mt-1.5 divide-y divide-gray-100">
            {sentence.rewrite.edits.map((edit, i) => (
              <li key={i} className="flex flex-wrap justify-between gap-1 py-2 leading-5">
                <span className="break-all">{edit.before} → {edit.after}</span>
                <span>{edit.reason}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
      <SentenceHistoryPanel locked={disabled || editing} sessionId={session.session_id}
        sentenceId={sentence.id} revision={session.revision} onChanged={onChanged} />
    </div>
  );
}

export default function RewriteComparison(props) {
  const { session, sentence, index, navigation, paragraph, busy, editing, onSelect, onExportReview } = props;
  if (session.status !== 'completed') {
    return <p className="p-5 text-sm text-gray-600">{session.status === 'failed'
      ? '改写未完成，原文仍保留。' : '正在逐段检查，完成后会在这里显示修改前后的文字。'}</p>;
  }
  const { view } = navigation;
  return (
    <section aria-label="批注与修改" className="flex min-h-0 flex-1 flex-col bg-white">
      <Navigation session={session} index={index} navigation={navigation} paragraph={paragraph}
        disabled={busy || editing} onSelect={onSelect} />
      <div ref={props.bodyRef} key={view + sentence?.id} className="min-h-0 flex-1 overflow-y-auto p-4 custom-scrollbar">
        {view === 'overview' ? <RewriteOverview session={session} index={index} busy={busy} onSelect={onSelect} />
          : view === 'list' ? <ReviewList index={index} sentence={sentence} session={session} onSelect={onSelect} />
          : <SentenceDetails {...props} />}
      </div>
      {index.reviews.length > 0 && <footer className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-t border-gray-100 px-3 py-2 text-xs text-gray-600 sm:px-4">
        <div className="flex items-center gap-3">
          <span className="border-b-2 border-dotted border-amber-600 pb-0.5">橙色点线表示批注</span>
          {index.changes.length > 0 && <span className="rounded-sm bg-emerald-100 px-1 py-0.5 text-emerald-900">绿底表示改动</span>}
        </div>
        {index.live.length > 0 && <button type="button" onClick={onExportReview} disabled={editing || busy}
          className="flex items-center gap-1.5 py-1.5 font-medium text-blue-700 hover:underline disabled:opacity-40">
          <Download size={14} />导出带批注 Word
          {index.live.length < index.reviews.length && '（' + index.live.length + ' 条）'}
        </button>}
      </footer>}
    </section>
  );
}
