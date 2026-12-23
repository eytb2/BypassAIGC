import React, { useMemo, useState } from 'react';
import toast from 'react-hot-toast';
import { AlertTriangle, CheckCircle2, FileText, Link2, Loader2, Upload } from 'lucide-react';
import { wordDocsAPI } from '../../api';

const LEVEL_TEXT = {
  exact: {
    tone: 'red',
    title: '这份文档与已有版本内容完全相同',
    hint: '建议直接打开已有版本继续修改，无需重复上传。也可以另存为新版本。',
  },
  strong: {
    tone: 'amber',
    title: '这份文档与已有版本高度相似',
    hint: '很可能是同一份文稿的新版本，推荐关联到已有文档，保留完整的修改脉络。',
  },
  hint: {
    tone: 'blue',
    title: '这份文档与已有版本部分相似',
    hint: '可能是相关稿件。确认是同一文稿后再关联，否则请保持独立。',
  },
};

function percent(score) {
  return `${Math.round((score || 0) * 100)}%`;
}

function formatTime(value) {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString();
}

/**
 * 上传确认：预检结果只提供建议，是否关联始终由用户决定。
 *
 * props:
 * - precheck: 上传接口返回的预检结果 { suggestion, candidates }
 * - filename: 本次上传的文件名
 * - busy: 是否正在提交
 * - onConfirm({ documentId, parentSessionId, openExisting }): 用户做出选择
 * - onCancel(): 用户取消本次上传
 */
export default function UploadConfirmDialog({ precheck, filename, busy, onConfirm, onCancel }) {
  const candidates = precheck?.candidates || [];
  const level = candidates.length ? precheck?.suggestion : 'independent';
  const text = LEVEL_TEXT[level];
  // 默认值：高度相似时预选第一项并推荐关联；低相似时默认独立，用户可以手动选择关联。
  const defaultId = level === 'exact' || level === 'strong' ? candidates[0]?.document_id : '';
  const [choice, setChoice] = useState(defaultId);
  const [openExisting, setOpenExisting] = useState(false);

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

  const selected = groups.find((group) => group.key === choice);
  const needsChoice = level !== 'independent' && !choice;
  const [showMustChoose, setShowMustChoose] = useState(false);

  const submit = () => {
    if (needsChoice && !openExisting) {
      setShowMustChoose(true);
      return;
    }
    if (openExisting && selected) {
      onConfirm({ openExisting: true, sessionId: selected.best.session_id });
      return;
    }
    onConfirm({ documentId: choice || null, parentSessionId: choice ? selected?.best.session_id : null });
  };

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
          <button type="button" onClick={onCancel} className="rounded-lg p-1.5 text-gray-400 hover:bg-gray-200/60 hover:text-gray-700" title="取消上传">
            ✕
          </button>
        </div>

        <div className="flex-1 space-y-4 overflow-y-auto p-5">
          <div className={`rounded-xl border p-4 text-[13px] leading-relaxed ${
            level === 'exact' ? 'border-red-200 bg-red-50 text-red-900'
              : level === 'strong' ? 'border-amber-200 bg-amber-50 text-amber-900'
                : level === 'hint' ? 'border-blue-200 bg-blue-50 text-blue-900'
                  : 'border-gray-200 bg-gray-50 text-gray-700'}`}>
            <p className="flex items-center gap-2 font-semibold">
              {level === 'independent' ? <CheckCircle2 className="h-4 w-4 flex-none" /> : <AlertTriangle className="h-4 w-4 flex-none" />}
              {text ? text.title : '没有找到相似的已有文档'}
            </p>
            <p className="mt-1">{text ? text.hint : '将作为新的独立文档保存。如果它其实是某个已有文稿的新版本，可以在下方手动关联。'}</p>
          </div>

          {groups.length > 0 && (
            <div>
              <p className="mb-2 text-[12px] font-semibold text-gray-500">相似的已有文档（仅在您自己的文档中比较）</p>
              <div className="space-y-2">
                {groups.map((group) => {
                  const best = group.best;
                  const active = choice === group.key;
                  return (
                    <label key={group.key}
                      className={`flex cursor-pointer items-start gap-3 rounded-xl border p-3 transition-colors ${
                        active ? 'border-ios-blue bg-blue-50/60' : 'border-gray-200 bg-white hover:bg-gray-50'}`}>
                      <input type="radio" name="link-choice" className="mt-1 w-4 h-4 text-ios-blue"
                        checked={active} onChange={() => { setChoice(group.key); setOpenExisting(false); setShowMustChoose(false); }} />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate text-[14px] font-semibold text-gray-900" title={best.original_filename}>
                            {best.original_filename}
                          </span>
                          <span className={`flex-none rounded-md px-1.5 py-0.5 font-mono text-[12px] font-bold ${
                            best.score >= 0.9 ? 'bg-red-100 text-red-700' : 'bg-amber-100 text-amber-700'}`}>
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
                      </div>
                    </label>
                  );
                })}
              </div>
            </div>
          )}

          {groups.length > 0 && (
            <label className="flex cursor-pointer items-center gap-3 rounded-xl border border-gray-200 p-3">
              <input type="radio" name="link-choice" className="mt-0.5 w-4 h-4 text-ios-blue"
                checked={choice === ''} onChange={() => { setChoice(''); setOpenExisting(false); setShowMustChoose(false); }} />
              <div>
                <p className="text-[14px] font-semibold text-gray-900">作为新的独立文档</p>
                <p className="text-[12px] text-gray-500">不与上面的任何文档关联，单独保存一份。</p>
              </div>
            </label>
          )}

          {level === 'exact' && selected && (
            <label className="flex cursor-pointer items-center gap-3 rounded-xl border border-emerald-200 bg-emerald-50/50 p-3">
              <input type="checkbox" className="w-4 h-4 text-emerald-600" checked={openExisting}
                onChange={(event) => {
                  setOpenExisting(event.target.checked);
                  setShowMustChoose(false);
                }} />
              <div>
                <p className="text-[14px] font-semibold text-emerald-800">直接打开已有版本，不再保存这次上传</p>
                <p className="text-[12px] text-emerald-700">内容完全相同，继续在已有版本上修改可以保留完整的修改记录。</p>
              </div>
            </label>
          )}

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
              openExisting ? 'bg-emerald-600 hover:bg-emerald-700' : 'bg-ios-blue hover:bg-blue-600'}`}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" />
              : openExisting ? <FileText className="h-4 w-4" /> : <Link2 className="h-4 w-4" />}
            {openExisting ? '打开已有版本' : (choice ? '关联到所选文档' : '保存为独立文档')}
          </button>
        </div>
      </div>
    </div>
  );
}
