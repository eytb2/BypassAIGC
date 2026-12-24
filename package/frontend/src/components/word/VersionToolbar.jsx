import React, { useEffect, useMemo, useState } from 'react';
import toast from 'react-hot-toast';
import { AlertTriangle, Check, Copy, FileUp, Loader2, Lock, Pencil, Tag, X } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { wordDocsAPI } from '../../api';
import ImportDocumentDialog from './ImportDocumentDialog';
import { CNKI_REWRITE, rewriteScope } from './cnkiRewrite.mjs';

const MARK_STATES = [
  { value: 'pending', label: '待复查', className: 'bg-amber-100 text-amber-800' },
  { value: 'done', label: '已复查', className: 'bg-emerald-100 text-emerald-800' },
  { value: 'skipped', label: '跳过', className: 'bg-gray-200 text-gray-600' },
];

const SCOPES = [
  { value: 'full', title: '全文', desc: '保留当前全文，所有可优化句子重新生成建议' },
  { value: 'review', title: '复查标记', desc: '保留当前全文，只重新生成「待复查」的句子；已复查和跳过的不会重新生成' },
  { value: 'selection', title: '选段', desc: '保留当前全文，只重新生成勾选的句子' },
];

function formatRate(value) {
  return value === null || value === undefined ? '未填写' : `${value}%`;
}

/**
 * 版本工具条：定稿锁定、查重率 / AIGC 率 / 备注、复制为新草稿、复查标记。
 *
 * 所有会修改正文或信息的操作都带上 revision（页面最后读到的修订号），
 * 版本已被其他操作更新时后端返回 409，提示刷新后再试，避免相互覆盖。
 *
 * props:
 * - session: 当前版本
 * - activeSentenceId: 当前选中的句子，用于设置复查标记
 * - selecting: 是否处于选段模式（用于选段复制）
 * - selectedIds: 选中的句子 id
 * - onToggleSelecting(): 进入 / 退出选段模式
 * - onToggleSentence(sentenceId): 在选段模式下勾选 / 取消勾选一句（用于句子列表）
 * - onForked(draft): 复制完成后，用新草稿打开
 * - onChanged(session): 信息或锁定状态变化后更新页面
 * - onRevisionConflict(): 遇到版本冲突时刷新页面
 */
export default function VersionToolbar({
  session, activeSentenceId, selecting, selectedIds, onToggleSelecting, onToggleSentence, onForked, onChanged, onRevisionConflict,
}) {
  const [metaOpen, setMetaOpen] = useState(false);
  const [forkOpen, setForkOpen] = useState(false);
  const [marksOpen, setMarksOpen] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [imports, setImports] = useState([]);
  const navigate = useNavigate();
  const [busy, setBusy] = useState('');
  const [meta, setMeta] = useState({ check_rate: '', aigc_rate: '', note: '' });
  const [scope, setScope] = useState('full');
  const [sentenceListOpen, setSentenceListOpen] = useState(false);  // 选段模式下的句子列表

  useEffect(() => {
    let cancelled = false;
    wordDocsAPI.listImports(session.session_id)
      .then(({ data }) => { if (!cancelled) setImports(data.imports || []); })
      .catch(() => { if (!cancelled) setImports([]); });
    return () => { cancelled = true; };
  }, [session.session_id]);

  const revision = session.revision || 0;
  const isRewrite = session.processing_mode === CNKI_REWRITE;
  const marks = useMemo(
    () => new Map((session.review_marks || []).map((mark) => [mark.sentence_id, mark.state])),
    [session.review_marks],
  );
  const markedCount = session.review_marks?.length || 0;
  // 各范围会重新生成多少句：与后端规则一致。复查范围只算「待复查」，已复查与跳过的只是记录。
  const pendingMarks = (session.review_marks || []).filter((mark) => (mark.state || 'pending') === 'pending');
  const settledMarks = markedCount - pendingMarks.length;
  const allSentences = useMemo(
    () => (session.paragraphs || []).flatMap((p) => p.sentences || []),
    [session.paragraphs],
  );
  const fullCount = allSentences.filter((s) => s.needs_mod && String(s.original_text || '').trim()).length;
  const pendingByScope = {
    full: fullCount,
    review: pendingMarks.filter((mark) => allSentences.some((s) => s.id === mark.sentence_id)).length,
    selection: selecting ? selectedIds.length : null,
  };

  const run = async (key, task, successMessage) => {
    setBusy(key);
    try {
      const result = await task();
      // 成功提示可以是一段固定文字，也可以根据操作结果生成（传入函数时在操作完成后调用）。
      const message = typeof successMessage === 'function' ? successMessage(result) : successMessage;
      if (message) toast.success(message);
      if (result) onChanged?.(result);
      return true;
    } catch (err) {
      const detail = err.response?.data?.detail;
      if (err.response?.status === 409) {
        toast.error('这个版本刚被其他操作更新，正在刷新，请确认后再试');
        onRevisionConflict?.();
      } else if (err.response?.status === 423) {
        toast.error('该版本已定稿锁定，请先解锁或复制为新草稿');
      } else {
        toast.error(typeof detail === 'string' ? detail : '操作失败，请稍后重试');
      }
      return false;
    } finally {
      setBusy('');
    }
  };

  const openMeta = () => {
    setMeta({
      check_rate: session.check_rate ?? '',
      aigc_rate: session.aigc_rate ?? '',
      note: session.note || '',
    });
    setMetaOpen(true);
  };

  const saveMeta = () => run('meta', async () => {
    const payload = { note: meta.note };
    payload.check_rate = meta.check_rate === '' ? null : Number(meta.check_rate);
    payload.aigc_rate = meta.aigc_rate === '' ? null : Number(meta.aigc_rate);
    const { data } = await wordDocsAPI.updateMeta(session.session_id, payload, revision);
    setMetaOpen(false);
    return data;
  }, '已保存');

  const toggleLock = () => run('lock', async () => {
    const { data } = await wordDocsAPI.setLocked(session.session_id, !session.locked, revision);
    return data;
  }, session.locked ? '已解除定稿锁定' : '已定稿锁定，正文不可再修改');

  const fork = async () => {
    if (scope === 'selection' && !selecting) {
      // 选段：先进入选段模式，由用户在正文中勾选句子。
      onToggleSelecting?.();
      setForkOpen(false);
      toast(isRewrite ? '请选择需要改写的句子' : '请在左侧文档中勾选需要重新生成的句子', { icon: '✏️' });
      return;
    }
    let draft = null;
    const ok = await run('fork', async () => {
      const { data } = await wordDocsAPI.forkSession(
        session.session_id, scope, scope === 'selection' ? selectedIds : null,
      );
      draft = data;
      // 不把新草稿合并进当前版本的状态：它是另一个版本，由 onForked 打开。
      return null;
    }, () => isRewrite ? '已复制为新草稿' : (draft?.total_to_process > 0
      ? `已复制为新草稿，正在为 ${draft.total_to_process} 句重新生成建议`
      : '已复制为新草稿（没有需要重新生成的句子）'));
    if (ok) {
      setForkOpen(false);
      onToggleSelecting?.(false);
      onForked?.(draft);
    }
  };

  const toggleMark = (sentenceId, state) => run('marks', async () => {
    const next = new Map(marks);
    if (state) next.set(sentenceId, state); else next.delete(sentenceId);
    const { data } = await wordDocsAPI.updateMeta(session.session_id, {
      review_marks: Array.from(next, ([id, value]) => ({ sentence_id: id, state: value })),
    }, revision);
    return data;
  });

  const canEdit = !session.locked && session.status !== 'processing';

  return (
    <>
      <div className="flex flex-wrap items-center gap-1.5 border-b border-gray-100 bg-gray-50/70 px-3 py-2">
        <span className="mr-1 text-[12px] font-semibold text-gray-600">版本</span>

        <button type="button" onClick={openMeta}
          className="flex items-center gap-1 rounded-lg bg-white px-2.5 py-1 text-[12px] font-medium text-gray-700 shadow-xs hover:bg-gray-50">
          查重 {formatRate(session.check_rate)} · AIGC {formatRate(session.aigc_rate)}
          {session.note && <span className="ml-1 rounded bg-blue-50 px-1 text-[11px] text-ios-blue">有备注</span>}
        </button>

        <button type="button" disabled={busy === 'lock' || session.status === 'processing'} onClick={toggleLock}
          className={`flex items-center gap-1 rounded-lg px-2.5 py-1 text-[12px] font-medium disabled:opacity-50 ${
            session.locked ? 'bg-amber-100 text-amber-800 hover:bg-amber-200' : 'bg-white text-gray-700 shadow-xs hover:bg-gray-50'}`}>
          {busy === 'lock' ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Lock className="h-3.5 w-3.5" />}
          {session.locked ? '解除锁定' : '定稿锁定'}
        </button>

        <button type="button" disabled={busy === 'fork'} onClick={() => setForkOpen(true)}
          className="flex items-center gap-1 rounded-lg bg-blue-50 px-2.5 py-1 text-[12px] font-medium text-ios-blue hover:bg-blue-100 disabled:opacity-50">
          {busy === 'fork' ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Copy className="h-3.5 w-3.5" />}
          复制为新草稿
        </button>

        <button type="button" disabled={session.status === 'processing'} onClick={() => setImportOpen(true)}
          className="flex items-center gap-1 rounded-lg bg-white px-2.5 py-1 text-[12px] font-medium text-gray-700 shadow-xs hover:bg-gray-50 disabled:opacity-50"
          title="把在外部修改过的 Word 导入为这份文档的新版本">
          <FileUp className="h-3.5 w-3.5" />
          导入外部文档
        </button>

        <button type="button" onClick={() => setMarksOpen((value) => !value)}
          className={`flex items-center gap-1 rounded-lg px-2.5 py-1 text-[12px] font-medium ${
            marksOpen ? 'bg-gray-200 text-gray-900' : 'bg-white text-gray-700 shadow-xs hover:bg-gray-50'}`}>
          <Tag className="h-3.5 w-3.5" />
          复查标记{markedCount > 0 && ` (${markedCount})`}
        </button>

        {selecting && (
          <span className="ml-auto flex items-center gap-2 text-[12px] text-gray-600">
            <Pencil className="h-3.5 w-3.5" />
            已选 {selectedIds.length} 句
            <button type="button" onClick={() => { setForkOpen(true); setScope('selection'); }}
              disabled={selectedIds.length === 0}
              className="rounded-lg bg-ios-blue px-2.5 py-1 font-semibold text-white hover:bg-blue-600 disabled:opacity-50">
              {isRewrite ? '复制并改写所选句子' : '复制并重新生成所选句子'}
            </button>
            <button type="button" onClick={() => onToggleSelecting?.(false)}
              className="rounded-lg px-2 py-1 text-gray-500 hover:bg-gray-200">取消选择</button>
            <button type="button" onClick={() => setSentenceListOpen((value) => !value)}
              className={`rounded-lg px-2 py-1 hover:bg-gray-200 ${sentenceListOpen ? 'bg-gray-200 text-gray-900' : 'text-gray-600'}`}>
              {sentenceListOpen ? '收起句子列表' : '从列表中选择'}
            </button>
          </span>
        )}
      </div>

      {/* 选段模式的句子列表：正文中只有标红或标绿的句子可以点击，这里列出全文的每一句，
          因此没有标色的句子也可以勾选。与在正文中勾选使用同一份已选列表。 */}
      {selecting && sentenceListOpen && (
        <div className="max-h-64 overflow-y-auto border-b border-gray-100 bg-white px-3 py-2">
          <p className="mb-1.5 text-[12px] text-gray-500">
            {isRewrite ? '可以勾选没有标色的句子，未勾选的句子原样保留。'
              : '勾选需要重新生成建议的句子（包括没有标色的句子）。未勾选的句子会原样保留。'}
          </p>
          <ul className="space-y-0.5">
            {allSentences.map((sentence) => {
              const text = sentence.current_text || sentence.original_text || '';
              if (!text.trim()) return null;
              const checked = selectedIds.includes(sentence.id);
              return (
                <li key={sentence.id}>
                  <label className={`flex cursor-pointer items-start gap-2 rounded-lg px-2 py-1 text-[12px] hover:bg-gray-50 ${checked ? 'bg-blue-50/60' : ''}`}>
                    <input type="checkbox" className="mt-0.5 h-3.5 w-3.5 text-ios-blue" checked={checked}
                      onChange={() => onToggleSentence?.(sentence.id)} />
                    <span className={`min-w-0 flex-1 truncate ${checked ? 'text-gray-900' : 'text-gray-700'}`} title={text}>
                      {sentence.is_applied && <span className="mr-1 rounded bg-emerald-100 px-1 text-[11px] text-emerald-700">已改</span>}
                      {!sentence.is_applied && sentence.needs_mod && <span className="mr-1 rounded bg-red-100 px-1 text-[11px] text-red-700">待改</span>}
                      {text}
                    </span>
                  </label>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {imports.length > 0 && (
        <div className="border-b border-gray-100 bg-white px-3 py-1.5 text-[12px] text-gray-600">
          <span className="font-medium text-gray-700">导入记录：</span>
          {imports.map((record) => (
            <span key={record.id} className="mr-3 inline-flex items-center gap-1" title={record.note || record.filename}>
              <FileUp className="h-3 w-3 text-gray-400" />
              {record.filename}
              <span className="text-gray-400">
                （新增 {record.counts?.added ?? 0} · 删除 {record.counts?.removed ?? 0} · 修改 {record.counts?.modified ?? 0}）
                {record.limited_blocks > 0 && <span className="text-amber-700">· 含 {record.limited_blocks} 处未能逐句对应的大范围改写</span>}
              </span>
            </span>
          ))}
        </div>
      )}

      {session.locked && (
        <div className="flex items-center gap-1.5 bg-amber-50 px-4 py-1.5 text-[12px] text-amber-800">
          <Lock className="h-3.5 w-3.5 flex-none" />
          这个版本已定稿锁定：正文不能修改，仍可录入查重率、AIGC 率与备注，或复制为新草稿继续修改。
        </div>
      )}

      {marksOpen && (
        <div className="border-b border-gray-100 bg-white px-3 py-2">
          <p className="mb-1.5 text-[12px] text-gray-500">{isRewrite ? '添加标记后，可在复制新草稿时只改写待复查的句子。'
            : '为句子添加复查标记，方便之后集中复查或按标记重新生成建议。'}</p>
          {markedCount === 0 ? (
            <p className="text-[12px] text-gray-400">还没有复查标记。选中一个句子后，在下方为它设置标记。</p>
          ) : (
            <ul className="max-h-40 space-y-1 overflow-y-auto">
              {(session.review_marks || []).map((mark) => {
                const sentence = session.paragraphs.flatMap((p) => p.sentences).find((s) => s.id === mark.sentence_id);
                if (!sentence) return null;
                const state = MARK_STATES.find((item) => item.value === mark.state) || MARK_STATES[0];
                return (
                  <li key={mark.sentence_id} className="flex items-center gap-2 text-[12px]">
                    <button type="button" onClick={() => onToggleSelecting?.(false, mark.sentence_id)}
                      className="min-w-0 flex-1 truncate text-left text-gray-700 hover:text-ios-blue"
                      title={sentence.current_text}>
                      {sentence.current_text}
                    </button>
                    <span className={`flex-none rounded-full px-2 py-0.5 font-medium ${state.className}`}>{state.label}</span>
                    <button type="button" disabled={busy === 'marks'} onClick={() => toggleMark(mark.sentence_id, null)}
                      className="flex-none rounded p-1 text-gray-400 hover:bg-gray-100 hover:text-gray-700" title="清除标记">
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
          {activeSentenceId && (
            <div className="mt-2 flex flex-wrap items-center gap-1.5 border-t border-gray-100 pt-2 text-[12px]">
              <span className="text-gray-500">当前句子：</span>
              {MARK_STATES.map((item) => (
                <button key={item.value} type="button" disabled={busy === 'marks'}
                  onClick={() => toggleMark(activeSentenceId, marks.get(activeSentenceId) === item.value ? null : item.value)}
                  className={`rounded-full px-2.5 py-0.5 font-medium disabled:opacity-50 ${
                    marks.get(activeSentenceId) === item.value ? item.className : 'bg-gray-100 text-gray-600 hover:bg-gray-200'}`}>
                  {item.label}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {metaOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-modal="true">
          <div className="w-full max-w-md rounded-2xl bg-white p-5 shadow-2xl">
            <div className="mb-4 flex items-center justify-between">
              <h3 className="text-[15px] font-bold text-gray-900">查重率、AIGC 率与备注</h3>
              <button type="button" onClick={() => setMetaOpen(false)} className="rounded-lg p-1 text-gray-400 hover:bg-gray-100">
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="space-y-3">
              <div className="grid grid-cols-2 gap-3">
                <label className="block">
                  <span className="mb-1 block text-[12px] font-medium text-gray-600">查重率（%）</span>
                  <input type="number" min="0" max="100" step="0.1" value={meta.check_rate}
                    onChange={(event) => setMeta({ ...meta, check_rate: event.target.value })}
                    placeholder="未填写"
                    className="w-full rounded-xl bg-gray-50 px-3 py-2 text-[14px] outline-none focus:ring-2 focus:ring-ios-blue/20" />
                </label>
                <label className="block">
                  <span className="mb-1 block text-[12px] font-medium text-gray-600">AIGC 率（%）</span>
                  <input type="number" min="0" max="100" step="0.1" value={meta.aigc_rate}
                    onChange={(event) => setMeta({ ...meta, aigc_rate: event.target.value })}
                    placeholder="未填写"
                    className="w-full rounded-xl bg-gray-50 px-3 py-2 text-[14px] outline-none focus:ring-2 focus:ring-ios-blue/20" />
                </label>
              </div>
              <label className="block">
                <span className="mb-1 block text-[12px] font-medium text-gray-600">备注</span>
                <textarea rows={3} maxLength={2000} value={meta.note}
                  onChange={(event) => setMeta({ ...meta, note: event.target.value })}
                  placeholder="备注会作为修改参考提供给模型，例如：专业术语不要改动。"
                  className="w-full resize-none rounded-xl bg-gray-50 px-3 py-2 text-[14px] outline-none focus:ring-2 focus:ring-ios-blue/20" />
              </label>
              <p className="flex items-start gap-1.5 text-[12px] text-gray-500">
                <Check className="mt-0.5 h-3.5 w-3.5 flex-none text-emerald-600" />
                备注会随同句子的修改历史一起，作为有长度上限的参考提供给模型。
              </p>
            </div>
            <div className="mt-5 flex justify-end gap-2">
              <button type="button" onClick={() => setMetaOpen(false)}
                className="rounded-xl bg-gray-100 px-4 py-2 text-[13px] font-semibold text-gray-700 hover:bg-gray-200">取消</button>
              <button type="button" disabled={busy === 'meta'} onClick={saveMeta}
                className="flex items-center gap-1.5 rounded-xl bg-ios-blue px-5 py-2 text-[13px] font-semibold text-white hover:bg-blue-600 disabled:opacity-60">
                {busy === 'meta' && <Loader2 className="h-3.5 w-3.5 animate-spin" />}保存
              </button>
            </div>
          </div>
        </div>
      )}

      {importOpen && (
        <ImportDocumentDialog
          session={session}
          onClose={() => setImportOpen(false)}
          onImported={(imported) => navigate(`/word-session/${imported.session_id}`)}
        />
      )}

      {forkOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-modal="true">
          <div className="w-full max-w-md rounded-2xl bg-white p-5 shadow-2xl">
            <div className="mb-1 flex items-center justify-between">
              <h3 className="text-[15px] font-bold text-gray-900">复制为新草稿</h3>
              <button type="button" onClick={() => setForkOpen(false)} className="rounded-lg p-1 text-gray-400 hover:bg-gray-100">
                <X className="h-4 w-4" />
              </button>
            </div>
            <p className="mb-3 text-[12px] leading-relaxed text-gray-500">
              {isRewrite ? '以当前全文为基础生成新草稿，选择需要检查的范围。'
                : '新草稿会完整保留这个版本当前的全文（包括已采纳和手改的句子）。选择只决定哪些句子需要重新生成建议。'}
            </p>
            <div className="space-y-2">
              {SCOPES.map((option) => (
                <label key={option.value}
                  className={`flex cursor-pointer items-start gap-2.5 rounded-xl border p-3 ${
                    scope === option.value ? 'border-ios-blue bg-blue-50/60' : 'border-gray-200 hover:bg-gray-50'}`}>
                  <input type="radio" name="toolbar-fork-scope" className="mt-0.5 h-4 w-4 text-ios-blue"
                    checked={scope === option.value} onChange={() => setScope(option.value)} />
                  <span>
                    <span className="block text-[14px] font-semibold text-gray-900">{option.title}</span>
                    <span className="block text-[12px] text-gray-500">{isRewrite ? rewriteScope[option.value] : option.desc}</span>
                  </span>
                </label>
              ))}
            </div>
            <p className="mt-3 flex items-start gap-1.5 rounded-lg bg-blue-50 p-2 text-[12px] text-blue-800">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 flex-none" />
              {(() => {
                if (isRewrite) return '按本地规则直接改写，不调用模型。原版本保持不变，可在新草稿中查看修改对比。';
                const count = pendingByScope[scope];
                if (count === null) return '点击「去正文中选择句子」后，在文档中勾选需要重新生成的句子。只有勾选的句子会调用模型，原版本保持不变。';
                if (count === 0) {
                  if (scope === 'review' && settledMarks > 0) {
                    return `没有「待复查」的句子：${settledMarks} 处标记是已复查或跳过的状态，不会重新生成。新草稿会直接完成，不调用模型。`;
                  }
                  return '没有需要重新生成的句子。新草稿会直接完成，不调用模型。';
                }
                const extra = scope === 'review' && settledMarks > 0
                  ? `另外 ${settledMarks} 处已复查或跳过的标记不会重新生成。` : '';
                return `复制后会在后台为 ${count} 句重新生成建议，这会调用模型；其余句子原样保留。${extra}原版本保持不变。`;
              })()}
            </p>
            <div className="mt-5 flex justify-end gap-2">
              <button type="button" onClick={() => setForkOpen(false)}
                className="rounded-xl bg-gray-100 px-4 py-2 text-[13px] font-semibold text-gray-700 hover:bg-gray-200">取消</button>
              <button type="button" disabled={busy === 'fork'} onClick={fork}
                className="flex items-center gap-1.5 rounded-xl bg-ios-blue px-5 py-2 text-[13px] font-semibold text-white hover:bg-blue-600 disabled:opacity-60">
                {busy === 'fork' && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                {scope === 'selection' && !selecting ? '去正文中选择句子' : isRewrite ? '复制并改写' : '复制并重新生成'}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
