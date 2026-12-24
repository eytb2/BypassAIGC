import React, { useState } from 'react';
import toast from 'react-hot-toast';
import {
  AlertTriangle, CheckCircle2, ChevronDown, ChevronRight, Copy, FileText, GitBranch,
  History, Link2, Loader2, Lock, Pencil, Trash2, Unlock, X,
} from 'lucide-react';
import { wordDocsAPI } from '../../api';
import { CNKI_REWRITE, rewriteScope } from './cnkiRewrite.mjs';

function formatTime(value) {
  if (!value) return '';
  const date = new Date(/(Z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : value + 'Z');
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString();
}

function formatRate(value) {
  return value === null || value === undefined ? '—' : `${value}%`;
}

const SCOPE_OPTIONS = [
  { value: 'full', title: '全文', desc: '保留当前全文，所有可优化句子重新生成建议' },
  { value: 'review', title: '复查标记', desc: '保留当前全文，只重新生成带复查标记的句子' },
  { value: 'selection', title: '选段', desc: '保留当前全文，只重新生成所选句子' },
];

/**
 * 版本面板：一个文档的全部版本。
 * 每个版本是一个独立的会话；新草稿通过 fork 产生，并记录它来自哪个版本。
 *
 * props:
 * - document: { document_id, name, versions: [...] }
 * - isAdmin: 是否管理员（管理员可代为操作，登记仍记在会话所有者名下）
 * - onOpen(sessionId): 打开某个版本
 * - onChanged(): 数据发生变化后刷新
 * - onCompare(sessionId): 打开与另一版本的对比
 * - onFork(sessionId, scope): 需要先在正文中选择句子时，由父级处理选段复制
 * - documents: 本人全部文档（用于「调整关联」把版本移到另一份文档）
 */
export default function DocumentVersionsPanel({ document: doc, isAdmin, onOpen, onChanged, onCompare, onFork, documents = [], embedded = false }) {
  const [expanded, setExpanded] = useState(true);
  // embedded：外层已经提供文档名与折叠按钮，面板不再重复显示标题栏。
  const [renaming, setRenaming] = useState(false);
  const [name, setName] = useState(doc.name || '');
  const [busyId, setBusyId] = useState(null);
  const [error, setError] = useState('');
  const [metaFor, setMetaFor] = useState(null);   // 正在编辑信息的版本
  const [meta, setMeta] = useState({ check_rate: '', aigc_rate: '', note: '' });
  const [forkFor, setForkFor] = useState(null);   // 正在选择复制范围的版本
  const [forkScope, setForkScope] = useState('full');
  const [moveFor, setMoveFor] = useState(null);       // 正在调整关联的版本
  const [moveTarget, setMoveTarget] = useState('');

  const versions = doc.versions || [];
  const isRewrite = versions.find(item => item.session_id === forkFor)?.processing_mode === CNKI_REWRITE;
  const run = async (id, task, successMessage) => {
    setBusyId(id);
    setError('');
    try {
      await task();
      if (successMessage) toast.success(successMessage);
      await onChanged();
    } catch (err) {
      const detail = err.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : '操作失败，请稍后重试');
      if (err.response?.status === 409) {
        // 版本已被其他操作更新：刷新后让用户看到最新内容，再决定是否重试。
        await onChanged();
        setError('这个版本刚被其他操作更新，已刷新，请确认后重试。');
      }
    } finally {
      setBusyId(null);
    }
  };

  const rename = async () => {
    const clean = name.trim();
    if (!clean) return;
    await run('rename', async () => {
      await wordDocsAPI.renameDocument(doc.document_id, clean);
    }, '已重命名');
    setRenaming(false);
  };

  const openMeta = (version) => {
    setMetaFor(version.session_id);
    setMeta({ check_rate: version.check_rate ?? '', aigc_rate: version.aigc_rate ?? '', note: version.note || '' });
  };

  const saveMeta = async () => {
    const version = versions.find((item) => item.session_id === metaFor);
    if (!version) return;
    const payload = {};
    if (meta.check_rate === '') payload.check_rate = null; else payload.check_rate = Number(meta.check_rate);
    if (meta.aigc_rate === '') payload.aigc_rate = null; else payload.aigc_rate = Number(meta.aigc_rate);
    payload.note = meta.note;
    await run(metaFor, async () => {
      await wordDocsAPI.updateMeta(metaFor, payload, version.revision);
    }, '已保存');
    setMetaFor(null);
  };

  const fork = async () => {
    const version = versions.find((item) => item.session_id === forkFor);
    if (!version) return;
    if (forkScope === 'selection') {
      // 选段需要在正文中勾选句子，交给父级打开版本并进入选择模式。
      setForkFor(null);
      onFork?.(version.session_id, 'selection');
      return;
    }
    await run(forkFor, async () => {
      const { data } = await wordDocsAPI.forkSession(forkFor, forkScope);
      onOpen?.(data.session_id);
    }, '已复制为新草稿');
    setForkFor(null);
  };

  // 调整关联：把这个版本移到另一份文档（它自己的内容与修改历史保持不变）。
  const otherDocuments = (documents || []).filter((item) => item.document_id !== doc.document_id);
  const move = async () => {
    const version = versions.find((item) => item.session_id === moveFor);
    if (!version || !moveTarget) return;
    await run(moveFor, async () => {
      const target = otherDocuments.find((item) => item.document_id === moveTarget);
      await wordDocsAPI.moveSession(moveFor, moveTarget, target?.versions?.at(-1)?.session_id);
    }, '已调整关联');
    setMoveFor(null);
  };

  const toggleLock = (version) => run(version.session_id, async () => {
    await wordDocsAPI.setLocked(version.session_id, !version.locked, version.revision);
  }, version.locked ? '已解除定稿锁定' : '已定稿锁定');

  const unlink = (version) => run(version.session_id, async () => {
    await wordDocsAPI.unlinkSession(version.session_id);
  }, '已解除关联，成为独立文档');

  return (
    <div className="rounded-2xl border border-gray-100 bg-white shadow-xs">
      {!embedded && (
        <div className="flex items-start justify-between gap-3 p-3">
          <button type="button" className="flex min-w-0 flex-1 items-center gap-2 text-left"
            onClick={() => setExpanded((value) => !value)} aria-expanded={expanded}>
            {expanded ? <ChevronDown className="w-4 h-4 flex-none text-gray-400" /> : <ChevronRight className="w-4 h-4 flex-none text-gray-400" />}
            <div className="min-w-0 flex-1">
              {renaming ? (
                <input autoFocus value={name} maxLength={120}
                  onChange={(event) => setName(event.target.value)}
                  onKeyDown={(event) => { if (event.key === 'Enter') rename(); if (event.key === 'Escape') setRenaming(false); }}
                  className="w-full rounded-lg border border-ios-blue/50 px-2 py-1 text-[14px] font-semibold text-black outline-none" />
              ) : (
                <span className="block truncate text-[14px] font-semibold text-black" title={doc.name}>{doc.name}</span>
              )}
              <span className="text-[11px] text-ios-gray/70">
                {versions.length} 个版本 · 最近修改 {formatTime(doc.updated_at)}
              </span>
            </div>
          </button>
          <div className="flex flex-none items-center gap-1">
            <button type="button" disabled={renaming} onClick={() => { setName(doc.name || ''); setRenaming(true); }}
              className="rounded-lg p-1.5 text-gray-400 hover:bg-gray-100 hover:text-gray-700" title="重命名文档">
              {renaming ? <CheckCircle2 className="w-4 h-4" /> : <Pencil className="w-4 h-4" />}
            </button>
          </div>
        </div>
      )}

      {error && (
        <div className="mx-3 mb-2 rounded-lg bg-red-50 px-3 py-2 text-[12px] text-red-700">{error}</div>
      )}

      {(embedded || expanded) && (
        <ul className="space-y-1.5 px-3 pb-3">
          {versions.map((version, index) => {
            const busy = busyId === version.session_id;
            const parentIndex = versions.findIndex((item) => item.session_id === version.parent_session_id);
            const isLatest = index === versions.length - 1;
            return (
              <li key={version.session_id}
                className={`rounded-xl border p-2.5 transition-colors ${
                  version.locked ? 'border-amber-200 bg-amber-50/40' : 'border-gray-100 bg-white hover:border-gray-200'}`}>
                <div className="flex items-center gap-1.5">
                  <GitBranch className="w-3.5 h-3.5 flex-none text-gray-400" />
                  <button type="button" onClick={() => onOpen(version.session_id)} title={`打开版本：${version.original_filename}`}
                    className="min-w-0 flex-1 truncate text-left text-[13px] font-medium text-black hover:text-ios-blue">
                    第 {index + 1} 版 · {version.label || version.original_filename}
                  </button>
                  {version.status === 'processing' && (
                    <span className="flex flex-none items-center gap-1 rounded-full bg-blue-50 px-2 py-0.5 text-[11px] font-semibold text-ios-blue">
                      <Loader2 className="w-3 h-3 animate-spin" />生成中
                    </span>
                  )}
                  {version.status === 'failed' && (
                    <span className="flex-none rounded-full bg-amber-50 px-2 py-0.5 text-[11px] font-semibold text-amber-700">部分未完成</span>
                  )}
                  {version.locked && (
                    <span className="flex flex-none items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-800">
                      <Lock className="w-3 h-3" />已定稿
                    </span>
                  )}
                  {isLatest && !version.locked && version.status !== 'processing' && (
                    <span className="flex-none rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-semibold text-emerald-700">当前</span>
                  )}
                </div>

                <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 pl-5 text-[11px] text-gray-500">
                  <span>上传名：{version.original_filename}</span>
                  <span>{formatTime(version.created_at)}</span>
                  {version.processing_mode === CNKI_REWRITE && <span className="text-blue-700">知网降重</span>}
                  {parentIndex >= 0 && <span>源自第 {parentIndex + 1} 版</span>}
                  <span>已改 {version.modified_count || 0} 句</span>
                  {version.check_rate !== null && version.check_rate !== undefined && <span>查重 {formatRate(version.check_rate)}</span>}
                  {version.aigc_rate !== null && version.aigc_rate !== undefined && <span>AIGC {formatRate(version.aigc_rate)}</span>}
                  {version.review_marks?.length > 0 && <span>复查 {version.review_marks.length} 处</span>}
                </div>

                <div className="mt-2 flex flex-wrap items-center gap-1.5 pl-5">
                  <button type="button" onClick={() => onOpen(version.session_id)}
                    className="rounded-lg bg-gray-100 px-2.5 py-1 text-[12px] font-medium text-gray-700 hover:bg-gray-200">
                    打开
                  </button>
                  <button type="button" disabled={busy} onClick={() => { setForkFor(version.session_id); setForkScope('full'); }}
                    className="flex items-center gap-1 rounded-lg bg-blue-50 px-2.5 py-1 text-[12px] font-medium text-ios-blue hover:bg-blue-100 disabled:opacity-50">
                    <Copy className="w-3.5 h-3.5" />复制为新草稿
                  </button>
                  {index > 0 && onCompare && (
                    <button type="button" onClick={() => onCompare(version.session_id)}
                      className="flex items-center gap-1 rounded-lg bg-gray-50 px-2.5 py-1 text-[12px] font-medium text-gray-600 hover:bg-gray-100">
                      <History className="w-3.5 h-3.5" />对比
                    </button>
                  )}
                  <button type="button" disabled={busy || version.status === 'processing'} onClick={() => openMeta(version)}
                    className="rounded-lg px-2.5 py-1 text-[12px] font-medium text-gray-600 hover:bg-gray-100 disabled:opacity-50">
                    查重率 / 备注
                  </button>
                  <button type="button" disabled={busy || version.status === 'processing'} onClick={() => toggleLock(version)}
                    className={`flex items-center gap-1 rounded-lg px-2.5 py-1 text-[12px] font-medium disabled:opacity-50 ${
                      version.locked ? 'text-amber-700 hover:bg-amber-100' : 'text-gray-600 hover:bg-gray-100'}`}>
                    {version.locked ? <Unlock className="w-3.5 h-3.5" /> : <Lock className="w-3.5 h-3.5" />}
                    {version.locked ? '解除锁定' : '定稿锁定'}
                  </button>
                  {versions.length > 1 && (
                    <button type="button" disabled={busy} onClick={() => unlink(version)}
                      className="flex items-center gap-1 rounded-lg px-2.5 py-1 text-[12px] font-medium text-gray-600 hover:bg-gray-100 disabled:opacity-50"
                      title="从这份文档中移出，成为独立文档">
                      <Link2 className="w-3.5 h-3.5" />解除关联
                    </button>
                  )}
                  <button type="button" disabled={busy || otherDocuments.length === 0}
                    onClick={() => { setMoveFor(version.session_id); setMoveTarget(''); }}
                    className="flex items-center gap-1 rounded-lg px-2.5 py-1 text-[12px] font-medium text-gray-600 hover:bg-gray-100 disabled:opacity-50"
                    title={otherDocuments.length === 0 ? '没有其他可以关联的文档' : '把这个版本关联到另一份文档'}>
                    <Link2 className="w-3.5 h-3.5" />调整关联
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {metaFor && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-modal="true">
          <div className="w-full max-w-md rounded-2xl bg-white p-5 shadow-2xl">
            <div className="mb-4 flex items-center justify-between">
              <h3 className="text-[15px] font-bold text-gray-900">查重率、AIGC 率与备注</h3>
              <button type="button" onClick={() => setMetaFor(null)} className="rounded-lg p-1 text-gray-400 hover:bg-gray-100">
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="space-y-3">
              <div className="grid grid-cols-2 gap-3">
                <label className="block">
                  <span className="mb-1 block text-[12px] font-medium text-gray-600">查重率（%）</span>
                  <input type="number" min="0" max="100" step="0.1" value={meta.check_rate}
                    onChange={(event) => setMeta({ ...meta, check_rate: event.target.value })}
                    placeholder="未填写" className="w-full rounded-xl bg-gray-50 px-3 py-2 text-[14px] outline-none focus:ring-2 focus:ring-ios-blue/20" />
                </label>
                <label className="block">
                  <span className="mb-1 block text-[12px] font-medium text-gray-600">AIGC 率（%）</span>
                  <input type="number" min="0" max="100" step="0.1" value={meta.aigc_rate}
                    onChange={(event) => setMeta({ ...meta, aigc_rate: event.target.value })}
                    placeholder="未填写" className="w-full rounded-xl bg-gray-50 px-3 py-2 text-[14px] outline-none focus:ring-2 focus:ring-ios-blue/20" />
                </label>
              </div>
              <label className="block">
                <span className="mb-1 block text-[12px] font-medium text-gray-600">备注</span>
                <textarea rows={3} maxLength={2000} value={meta.note}
                  onChange={(event) => setMeta({ ...meta, note: event.target.value })}
                  placeholder="例如：这一版是导师审阅前的版本，查重结果见附件。"
                  className="w-full resize-none rounded-xl bg-gray-50 px-3 py-2 text-[14px] outline-none focus:ring-2 focus:ring-ios-blue/20" />
              </label>
              {versions.find((item) => item.session_id === metaFor)?.locked && (
                <p className="flex items-start gap-1.5 rounded-lg bg-amber-50 p-2 text-[12px] text-amber-800">
                  <AlertTriangle className="mt-0.5 w-3.5 h-3.5 flex-none" />
                  该版本已定稿锁定：仍可录入查重率、AIGC 率与备注，但不能修改正文。
                </p>
              )}
            </div>
            <div className="mt-5 flex justify-end gap-2">
              <button type="button" onClick={() => setMetaFor(null)}
                className="rounded-xl bg-gray-100 px-4 py-2 text-[13px] font-semibold text-gray-700 hover:bg-gray-200">取消</button>
              <button type="button" disabled={busyId === metaFor} onClick={saveMeta}
                className="flex items-center gap-1.5 rounded-xl bg-ios-blue px-5 py-2 text-[13px] font-semibold text-white hover:bg-blue-600 disabled:opacity-60">
                {busyId === metaFor && <Loader2 className="h-3.5 w-3.5 animate-spin" />}保存
              </button>
            </div>
          </div>
        </div>
      )}

      {moveFor && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-modal="true">
          <div className="w-full max-w-md rounded-2xl bg-white p-5 shadow-2xl">
            <div className="mb-1 flex items-center justify-between">
              <h3 className="text-[15px] font-bold text-gray-900">调整关联</h3>
              <button type="button" onClick={() => setMoveFor(null)} className="rounded-lg p-1 text-gray-400 hover:bg-gray-100">
                <X className="h-4 w-4" />
              </button>
            </div>
            <p className="mb-3 text-[12px] leading-relaxed text-gray-500">
              把这个版本移到另一份文档下。版本的内容与修改历史保持不变，只会从当前文档移出。
            </p>
            <div className="max-h-64 space-y-1.5 overflow-y-auto">
              {otherDocuments.map((item) => (
                <label key={item.document_id}
                  className={`flex cursor-pointer items-center gap-2.5 rounded-xl border p-3 ${
                    moveTarget === item.document_id ? 'border-ios-blue bg-blue-50/60' : 'border-gray-200 hover:bg-gray-50'}`}>
                  <input type="radio" name="move-target" className="h-4 w-4 text-ios-blue"
                    checked={moveTarget === item.document_id} onChange={() => setMoveTarget(item.document_id)} />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[14px] font-semibold text-gray-900">{item.name}</span>
                    <span className="block text-[12px] text-gray-500">{item.versions?.length || 0} 个版本</span>
                  </span>
                </label>
              ))}
            </div>
            <div className="mt-5 flex justify-end gap-2">
              <button type="button" onClick={() => setMoveFor(null)}
                className="rounded-xl bg-gray-100 px-4 py-2 text-[13px] font-semibold text-gray-700 hover:bg-gray-200">取消</button>
              <button type="button" disabled={busyId === moveFor || !moveTarget} onClick={move}
                className="rounded-xl bg-ios-blue px-5 py-2 text-[13px] font-semibold text-white hover:bg-blue-600 disabled:opacity-60">
                {busyId === moveFor && <Loader2 className="mr-1 inline h-3.5 w-3.5 animate-spin" />}调整关联
              </button>
            </div>
          </div>
        </div>
      )}

      {forkFor && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-modal="true">
          <div className="w-full max-w-md rounded-2xl bg-white p-5 shadow-2xl">
            <div className="mb-1 flex items-center justify-between">
              <h3 className="text-[15px] font-bold text-gray-900">复制为新草稿</h3>
              <button type="button" onClick={() => setForkFor(null)} className="rounded-lg p-1 text-gray-400 hover:bg-gray-100">
                <X className="w-4 h-4" />
              </button>
            </div>
            <p className="mb-3 text-[12px] leading-relaxed text-gray-500">
              {isRewrite ? '以当前全文为基础生成新草稿，选择需要检查的范围。'
                : '新草稿会完整保留这个版本当前的全文（包括已采纳和手改的句子）。下面的选择只决定哪些句子需要重新生成建议。'}
            </p>
            <div className="space-y-2">
              {SCOPE_OPTIONS.map((option) => (
                <label key={option.value}
                  className={`flex cursor-pointer items-start gap-2.5 rounded-xl border p-3 ${
                    forkScope === option.value ? 'border-ios-blue bg-blue-50/60' : 'border-gray-200 hover:bg-gray-50'}`}>
                  <input type="radio" name="fork-scope" className="mt-0.5 w-4 h-4 text-ios-blue"
                    checked={forkScope === option.value} onChange={() => setForkScope(option.value)} />
                  <span>
                    <span className="block text-[14px] font-semibold text-gray-900">{option.title}</span>
                    <span className="block text-[12px] text-gray-500">{isRewrite ? rewriteScope[option.value] : option.desc}</span>
                  </span>
                </label>
              ))}
            </div>
            <p className="mt-3 flex items-start gap-1.5 rounded-lg bg-blue-50 p-2 text-[12px] text-blue-800">
              <AlertTriangle className="mt-0.5 w-3.5 h-3.5 flex-none" />
              {isRewrite ? '按本地规则直接改写，不调用模型。原版本保持不变。'
                : '复制后会在后台为所选句子重新生成建议，这会调用模型。原版本保持不变。'}
            </p>
            <div className="mt-5 flex justify-end gap-2">
              <button type="button" onClick={() => setForkFor(null)}
                className="rounded-xl bg-gray-100 px-4 py-2 text-[13px] font-semibold text-gray-700 hover:bg-gray-200">取消</button>
              <button type="button" disabled={busyId === forkFor} onClick={fork}
                className="flex items-center gap-1.5 rounded-xl bg-ios-blue px-5 py-2 text-[13px] font-semibold text-white hover:bg-blue-600 disabled:opacity-60">
                {busyId === forkFor && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                {forkScope === 'selection' ? '去正文中选择句子' : isRewrite ? '复制并改写' : '复制并重新生成'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
