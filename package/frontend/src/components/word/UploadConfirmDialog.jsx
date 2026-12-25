import React, { useEffect, useMemo, useState } from 'react';
import toast from 'react-hot-toast';
import { AlertTriangle, CheckCircle2, ChevronDown, FileText, Link2, Loader2, Upload, X } from 'lucide-react';
import { wordDocsAPI } from '../../api';

const LEVEL_TEXT = {
  exact: {
    tone: 'red',
    title: '这份文档与已有版本内容完全相同',
    hint: '可以关联为该文档的新版本，也可以另存为独立文档。',
  },
  strong: {
    tone: 'amber',
    title: '这份文档与已有版本高度相似',
    hint: '很可能是同一份文稿的新版本，推荐关联到已有文档，保留完整的修改脉络。',
  },
  hint: {
    tone: 'blue',
    title: '这份文档与已有版本部分相似',
    hint: '可能是相关稿件。确认是同一文稿后再关联，否则请保存为独立文档。',
  },
};

const INDEPENDENT = 'independent';

function percent(score) {
  return score >= 1 ? '100%' : `${Math.min(99.99, Math.round((score || 0) * 10000) / 100)}%`;
}

function formatTime(value) {
  if (!value) return '';
  const date = new Date(/(Z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : value + 'Z');
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString();
}

function typeName(type) {
  return { added: '新增', removed: '删除', modified: '修改', same: '相同' }[type] || type;
}

/**
 * 上传确认：预检结果只提供建议，是否关联始终由用户决定。
 *
 * 选择有三种状态，彼此不同：
 * - null：还没有选择（有相似文档时必须选择后才能继续）
 * - 'independent'：保存为新的独立文档
 * - 文档标识：关联到该文档
 *
 * props:
 * - sessionId: 本次上传的临时会话 id
 * - precheck: 上传接口返回的预检结果 { suggestion, candidates }
 * - filename: 本次上传的文件名
 * - documents: 本人全部文档（相似度低时也可以手动选择关联）
 * - busy: 是否正在提交
 * - onConfirm({ documentId, parentSessionId, openExisting, sessionId }): 用户做出选择
 * - onCancel(): 用户取消本次上传
 */
export default function UploadConfirmDialog({ sessionId, precheck, filename, documents = [], busy, onConfirm, onCancel, rewrite, aiReview, aiRewrite, notesOnly }) {
  const candidates = precheck?.candidates || [];
  const level = candidates.length ? precheck?.suggestion : 'independent';
  const text = LEVEL_TEXT[level];

  // 默认值：高度相似时预选最相似的一项；否则不预选（不是「独立」），由用户明确选择。
  const [choice, setChoice] = useState(() => (
    level === 'exact' || level === 'strong' ? (candidates[0]?.document_id || candidates[0]?.session_id || null)
      : rewrite && !candidates.length ? INDEPENDENT : null
  ));
  // 「直接打开已有版本」只针对某一个完全相同的版本：记录的是那个版本自己的会话 id。
  const [openExistingId, setOpenExistingId] = useState(null);
  const [showMustChoose, setShowMustChoose] = useState(false);
  const [diffFor, setDiffFor] = useState(null);       // 正在查看差异的版本会话 id
  const [diff, setDiff] = useState(null);            // { rows, counts, limitedBlocks }
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffError, setDiffError] = useState('');
  const [manualOpen, setManualOpen] = useState(false);

  // 同一份文档的多个版本可能同时命中：按文档分组，每组展示相似度最高的版本。
  const groups = useMemo(() => {
    const byDocument = new Map();
    for (const candidate of candidates) {
      const key = candidate.document_id || candidate.session_id;
      const current = byDocument.get(key);
      if (!current || (candidate.score || 0) > (current.best.score || 0)) {
        byDocument.set(key, { key, best: candidate, versions: [candidate] });
      } else {
        current.versions.push(candidate);
      }
    }
    return Array.from(byDocument.values());
  }, [candidates]);

  const knownKeys = new Set(groups.map((group) => group.key));
  // 相似度不高、因此没有出现在候选里的文档：仍可以手动关联。
  const otherDocuments = (documents || []).filter((doc) => !knownKeys.has(doc.document_id));

  const selected = groups.find((group) => group.key === choice);
  const selectedDocument = documents.find((doc) => doc.document_id === choice) || null;
  const isIndependent = choice === INDEPENDENT;

  const choose = (next) => {
    setChoice(next);
    setOpenExistingId(null);
    setShowMustChoose(false);
  };

  // 切换所选版本时关闭正在查看的差异。
  useEffect(() => { setDiffFor(null); setDiff(null); setDiffError(''); }, [choice]);

  const viewDiff = async (event, versionSessionId) => {
    event.preventDefault();
    event.stopPropagation();
    if (diffFor === versionSessionId) { setDiffFor(null); setDiff(null); return; }
    setDiffFor(versionSessionId);
    setDiff(null);
    setDiffError('');
    setDiffLoading(true);
    try {
      // 新版本是本次上传，旧版本是已有版本：列出新增、删除与修改。
      const { data } = await wordDocsAPI.compareVersions(sessionId, versionSessionId);
      setDiff(data);
    } catch (err) {
      setDiffError(err.response?.data?.detail || '读取差异失败');
    } finally {
      setDiffLoading(false);
    }
  };

  const submit = () => {
    if (busy) return;
    if (!choice) {
      setShowMustChoose(true);
      return;
    }
    if (openExistingId) {
      // 打开的是所选的那个完全相同的版本，而不是「最相似的一个」。
      onConfirm({ openExisting: true, sessionId: openExistingId });
      return;
    }
    if (isIndependent) {
      onConfirm({ documentId: null, parentSessionId: null });
      return;
    }
    const latest = selected?.best?.session_id || selectedDocument?.versions?.slice(-1)?.[0]?.session_id || null;
    onConfirm({ documentId: choice, parentSessionId: latest });
  };

  const changes = (diff?.rows || []).filter((row) => row.type !== 'same');

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4 backdrop-blur-sm" role="dialog" aria-modal="true">
      <div className="flex max-h-[90vh] w-full max-w-xl flex-col overflow-hidden rounded-2xl border border-gray-100 bg-white shadow-2xl">
        <div className="flex items-start gap-3 border-b border-gray-100 bg-gray-50/80 p-4">
          <div className="flex h-10 w-10 flex-none items-center justify-center rounded-xl bg-blue-50 text-ios-blue">
            <Upload className="h-5 w-5" />
          </div>
          <div className="min-w-0 flex-1">
            <h3 className="text-[16px] font-bold text-gray-900">上传前请确认</h3>
            <p className="mt-0.5 truncate text-[13px] text-gray-500" title={filename}>{filename}</p>
          </div>
          <button type="button" onClick={onCancel} disabled={busy} title="取消上传"
            className="rounded-lg p-1.5 text-gray-400 hover:bg-gray-200/60 hover:text-gray-700 disabled:opacity-50">
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 space-y-4 overflow-y-auto p-5">
          {rewrite && <p className="rounded-lg bg-blue-50 px-3 py-2 text-[13px] leading-relaxed text-blue-900">
            {openExistingId ? '仅打开已有版本，不会执行本次知网降重。'
              : notesOnly ? '将创建一份校对稿。已有版本保持原样。'
              : '知网降重将根据本次上传的文件生成一份改稿，可查看修改对比。已有版本保持原样。'}
            {!openExistingId && aiReview && <span className="mt-1.5 block font-medium">
              {notesOnly ? '仅加批注，正文保持原样。确认后，符合条件的原文和大纲将发送给主润色模型，可能产生费用。'
                : '已开启 AI 通读复核。确认后，符合条件的原文、大纲、本地改稿和替换清单将发送给主润色模型，可能产生费用。撤销需有具体依据，替代表达由你确认，批注不改正文。'}
            </span>}
            {!openExistingId && aiRewrite && <span className="mt-1.5 block font-medium">
              已开启 AI 上下文改写。确认后，符合条件的原文、大纲、本地改稿和相关上下文将分批发送给配置的主润色模型，可能产生费用。校验通过的改写会直接写入新版本，请核对语义和数据。改写后检测分数也可能升高。
            </span>}
          </p>}
          <div className={`rounded-xl border p-4 text-[13px] leading-relaxed ${
            level === 'exact' ? 'border-red-200 bg-red-50 text-red-900'
              : level === 'strong' ? 'border-amber-200 bg-amber-50 text-amber-900'
                : level === 'hint' ? 'border-blue-200 bg-blue-50 text-blue-900'
                  : 'border-gray-200 bg-gray-50 text-gray-700'}`}>
            <p className="flex items-center gap-2 font-semibold">
              {level === 'independent' ? <CheckCircle2 className="h-4 w-4 flex-none" /> : <AlertTriangle className="h-4 w-4 flex-none" />}
              {text ? text.title : '没有找到相似的已有文档'}
            </p>
            <p className="mt-1">
              {text ? text.hint : '可以保存为新的独立文档。如果它其实是某个已有文稿的新版本，可以在下方手动选择要关联的文档。'}
            </p>
          </div>

          {groups.length > 0 && (
            <div>
              <p className="mb-2 text-[12px] font-semibold text-gray-500">相似的已有文档（仅在您自己的文档中比较）</p>
              <div className="space-y-2">
                {groups.map((group) => {
                  const best = group.best;
                  const active = choice === group.key;
                  const isExact = (best.score || 0) >= 1;
                  const canOpenExisting = isExact && choice === group.key;
                  return (
                    <div key={group.key}
                      className={`rounded-xl border transition-colors ${
                        active ? 'border-ios-blue bg-blue-50/60' : 'border-gray-200 bg-white hover:bg-gray-50'}`}>
                      <label className="flex cursor-pointer items-start gap-3 p-3">
                        <input type="radio" name="link-choice" className="mt-1 w-4 h-4 text-ios-blue"
                          checked={active} onChange={() => choose(group.key)} />
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center justify-between gap-2">
                            <span className="truncate text-[14px] font-semibold text-gray-900" title={best.original_filename}>
                              {best.original_filename}
                            </span>
                            <span className={`flex-none rounded-md px-1.5 py-0.5 font-mono text-[12px] font-bold ${
                              (best.score || 0) >= 0.9 ? 'bg-red-100 text-red-700' : 'bg-amber-100 text-amber-700'}`}>
                              {percent(best.score)}
                            </span>
                          </div>
                          <p className="mt-0.5 text-[12px] text-gray-500">
                            上传于 {formatTime(best.created_at)}
                            {best.modified_count > 0 && <> · 已改 {best.modified_count} 处</>}
                            {best.locked && ' · 已定稿'}
                            {group.versions.length > 1 && ` · 另有 ${group.versions.length - 1} 个相似版本`}
                          </p>
                          {best.name_match && (
                            <p className="mt-0.5 text-[11px] text-gray-400">文件名相近，仅供辅助参考，是否相同以内容为准。</p>
                          )}
                          <div className="mt-1.5 flex flex-wrap items-center gap-3 text-[12px]">
                            <button type="button" onClick={(event) => viewDiff(event, best.session_id)}
                              className="flex items-center gap-1 text-ios-blue hover:underline">
                              <ChevronDown className={`h-3.5 w-3.5 transition-transform ${diffFor === best.session_id ? 'rotate-180' : ''}`} />
                              {diffFor === best.session_id ? '收起差异' : '查看与这个版本的差异'}
                            </button>
                            {group.versions.length > 1 && (
                              <span className="text-gray-400">
                                相似的版本：{group.versions.map((v) => percent(v.score)).join('、')}
                              </span>
                            )}
                          </div>
                        </div>
                      </label>

                      {diffFor === best.session_id && (
                        <div className="border-t border-gray-100 px-3 pb-3 pt-2">
                          {diffLoading && <p className="text-[12px] text-gray-500">正在比较…</p>}
                          {diffError && <p className="text-[12px] text-red-600">{diffError}</p>}
                          {diff && (
                            <>
                              <p className="mb-1.5 text-[12px] text-gray-600">
                                相对「{best.original_filename}」：新增 {diff.counts?.added ?? 0} · 删除 {diff.counts?.removed ?? 0} · 修改 {diff.counts?.modified ?? 0}
                              </p>
                              {diff.limited_blocks > 0 && (
                                <p className="mb-1.5 text-[12px] text-amber-700">
                                  其中有一处大范围改写，无法逐句对应，按「整段删除 + 整段新增」显示。
                                </p>
                              )}
                              {changes.length === 0 ? (
                                <p className="text-[12px] text-gray-500">与这个版本内容一致，没有差异。</p>
                              ) : (
                                <ul className="max-h-48 space-y-1.5 overflow-y-auto text-[12px]">
                                  {changes.map((row, index) => (
                                    <li key={`${row.type}-${index}`}
                                      className={`rounded-lg border px-2 py-1.5 ${
                                        row.type === 'added' ? 'border-emerald-200 bg-emerald-50/60'
                                          : row.type === 'removed' ? 'border-red-200 bg-red-50/60'
                                            : 'border-blue-200 bg-blue-50/50'}`}>
                                      <span className="mr-1 font-semibold text-gray-500">{typeName(row.type)}</span>
                                      {row.type === 'removed' && <span className="text-red-800 line-through decoration-red-300">{row.old?.text}</span>}
                                      {row.type === 'added' && <span className="text-gray-900">{row.new?.text}</span>}
                                      {row.type === 'modified' && (
                                        <span>
                                          <span className="text-red-800 line-through decoration-red-300">{row.old?.text}</span>
                                          <span className="mx-1 text-gray-400">→</span>
                                          <span className="text-gray-900">{row.new?.text}</span>
                                        </span>
                                      )}
                                    </li>
                                  ))}
                                </ul>
                              )}
                            </>
                          )}
                        </div>
                      )}

                      {isExact && (
                        <label className="flex cursor-pointer items-center gap-3 border-t border-gray-100 px-3 py-2.5">
                          <input type="checkbox" className="w-4 h-4 text-emerald-600"
                            checked={canOpenExisting && openExistingId === best.session_id}
                            onChange={(event) => {
                              // 只有选中这个文档后才能选择打开它；打开的是这个完全相同的版本本身。
                              if (event.target.checked) { choose(group.key); setOpenExistingId(best.session_id); }
                              else setOpenExistingId(null);
                            }} />
                          <div>
                            <p className="text-[13px] font-semibold text-emerald-800">直接打开这个版本，不再保存这次上传</p>
                            <p className="text-[11px] text-emerald-700">内容完全相同，继续在已有版本上修改可以保留完整的修改记录。</p>
                          </div>
                        </label>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          <label className={`flex cursor-pointer items-center gap-3 rounded-xl border p-3 ${
            isIndependent ? 'border-ios-blue bg-blue-50/60' : 'border-gray-200 bg-white hover:bg-gray-50'}`}>
            <input type="radio" name="link-choice" className="mt-0.5 w-4 h-4 text-ios-blue"
              checked={isIndependent} onChange={() => choose(INDEPENDENT)} />
            <div>
              <p className="text-[14px] font-semibold text-gray-900">作为新的独立文档</p>
              <p className="text-[12px] text-gray-500">不与任何已有文档关联，单独保存一份。</p>
            </div>
          </label>

          <div>
            <button type="button" onClick={() => setManualOpen((value) => !value)}
              className="flex items-center gap-1 text-[12px] text-gray-600 hover:text-gray-900">
              <ChevronDown className={`h-3.5 w-3.5 transition-transform ${manualOpen ? 'rotate-180' : ''}`} />
              {manualOpen ? '收起' : '手动关联到其他文档'}（相似度较低时使用）
            </button>
            {manualOpen && (
              otherDocuments.length === 0 ? (
                <p className="mt-2 text-[12px] text-gray-500">没有其他可以关联的文档。</p>
              ) : (
                <div className="mt-2 max-h-48 space-y-1.5 overflow-y-auto">
                  {otherDocuments.map((doc) => {
                    const active = choice === doc.document_id;
                    return (
                      <label key={doc.document_id}
                        className={`flex cursor-pointer items-center gap-3 rounded-lg border p-2 text-[13px] ${
                          active ? 'border-ios-blue bg-blue-50/60' : 'border-gray-200 bg-white hover:bg-gray-50'}`}>
                        <input type="radio" name="link-choice" className="w-4 h-4 text-ios-blue"
                          checked={active} onChange={() => choose(doc.document_id)} />
                        <span className="min-w-0 flex-1 truncate text-gray-800" title={doc.name}>{doc.name}</span>
                        <span className="flex-none text-[11px] text-gray-400">{doc.versions?.length || 0} 个版本</span>
                      </label>
                    );
                  })}
                </div>
              )
            )}
          </div>

          {showMustChoose && (
            <p className="text-[13px] font-medium text-red-600">请选择是关联到已有文档，还是作为新的独立文档。</p>
          )}
        </div>

        <div className="flex items-center justify-between gap-3 border-t border-gray-100 bg-gray-50/80 p-4">
          <button type="button" onClick={onCancel} disabled={busy}
            className="rounded-xl px-4 py-2.5 text-[14px] font-semibold text-gray-600 hover:bg-gray-200 disabled:opacity-50">
            取消上传
          </button>
          <button type="button" onClick={submit} disabled={busy}
            className={`flex items-center gap-2 rounded-xl px-6 py-2.5 text-[14px] font-semibold text-white shadow-sm transition-colors disabled:opacity-60 ${
              openExistingId ? 'bg-emerald-600 hover:bg-emerald-700' : 'bg-ios-blue hover:bg-blue-600'}`}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" />
              : openExistingId ? <FileText className="h-4 w-4" /> : choice ? <Link2 className="h-4 w-4" /> : <Upload className="h-4 w-4" />}
            {openExistingId ? '打开已有版本' : notesOnly && choice
              ? (isIndependent ? '保存并校对' : '关联并校对')
              : rewrite && choice
              ? (isIndependent ? '保存并改写' : '关联并改写')
              : (isIndependent ? '保存为独立文档' : (choice ? '关联到所选文档' : '请选择'))}
          </button>
        </div>
      </div>
    </div>
  );
}
