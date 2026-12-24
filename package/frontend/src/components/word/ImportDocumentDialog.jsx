import React, { useRef, useState } from 'react';
import toast from 'react-hot-toast';
import { AlertTriangle, FileUp, Loader2, Minus, Plus, RefreshCw, X } from 'lucide-react';
import { wordDocsAPI, wordOptAPI } from '../../api';
import { CNKI_REWRITE } from './cnkiRewrite.mjs';

const STEP = { PICK: 'pick', UPLOADING: 'uploading', PREVIEW: 'preview', SAVING: 'saving' };

/**
 * 导入外部文档：把在外部修改过的 Word 导入为同一文档下的新版本。
 *
 * 流程：选择文件 → 预检上传（不调用模型）→ 展示与当前版本的逐句对齐 → 用户确认后才登记。
 * 外部文档会原样保存为新版本的原件，因此导出时基于正确的原件。
 *
 * props:
 * - session: 当前版本（作为对齐的基准）
 * - onClose(): 关闭
 * - onImported(importedSession): 导入完成后，用新版本打开
 */
export default function ImportDocumentDialog({ session, onClose, onImported }) {
  const [step, setStep] = useState(STEP.PICK);
  const [upload, setUpload] = useState(null);       // { sessionId, filename }
  const [preview, setPreview] = useState(null);     // 对齐结果 { rows, counts }
  const [note, setNote] = useState('');
  const [error, setError] = useState('');
  const inputRef = useRef(null);

  const discardUpload = async () => {
    if (upload?.sessionId) {
      await wordDocsAPI.discardPrecheck(upload.sessionId).catch(() => {});
    }
    setUpload(null);
  };

  const close = async () => {
    // 关闭时清理尚未登记的临时上传。
    if (step !== STEP.SAVING) await discardUpload();
    onClose();
  };

  const handleFile = async (file) => {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.docx')) {
      toast.error('请选择 .docx 格式的 Word 文档');
      return;
    }
    let pendingId;
    setStep(STEP.UPLOADING);
    setError('');
    try {
      // 预检上传：只解析文件，不调用模型。
      const { data } = await wordOptAPI.uploadDocx(file, session.processing_mode, null, { precheck: true });
      const uploaded = { sessionId: data.session_id, filename: data.filename || file.name };
      pendingId = uploaded.sessionId;
      setUpload(uploaded);
      // 与当前版本逐句对齐，供用户在确认前查看。
      const { data: alignment } = await wordDocsAPI.compareVersions(uploaded.sessionId, session.session_id, true);
      setPreview(alignment);
      setStep(STEP.PREVIEW);
    } catch (err) {
      console.error('读取外部文档失败:', err);
      setError(err.response?.data?.detail || '读取外部文档失败');
      if (pendingId) await wordDocsAPI.discardPrecheck(pendingId).catch(() => {});
      setUpload(null);
      setStep(STEP.PICK);
    }
  };

  const confirm = async () => {
    setStep(STEP.SAVING);
    try {
      const { data } = await wordDocsAPI.importDocument(session.session_id, upload.sessionId, note.trim() || null);
      toast.success('已导入为新版本');
      onImported(data.session);
    } catch (err) {
      console.error('导入失败:', err);
      setError(err.response?.data?.detail || '导入失败，请稍后重试');
      setStep(STEP.PREVIEW);
    }
  };

  const counts = preview?.counts || { same: 0, modified: 0, added: 0, removed: 0 };
  const changes = (preview?.rows || []).filter((row) => row.type !== 'same');

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4 backdrop-blur-sm" role="dialog" aria-modal="true">
      <div className="flex h-[85vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-gray-100 bg-white shadow-2xl">
        <div className="flex items-center justify-between border-b border-gray-100 bg-gray-50/80 px-4 py-3">
          <div className="min-w-0">
            <h3 className="text-[15px] font-bold text-gray-900">导入外部文档</h3>
            <p className="text-[12px] text-gray-500">把在外部修改过的 Word 导入为这份文档的新版本</p>
          </div>
          <button type="button" onClick={close} disabled={step === STEP.SAVING || step === STEP.UPLOADING}
            className="rounded-lg p-1.5 text-gray-400 hover:bg-gray-200/60 hover:text-gray-700 disabled:opacity-50" title="关闭">
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-4">
          {error && (
            <div className="mb-3 flex items-start gap-1.5 rounded-lg bg-red-50 px-3 py-2 text-[13px] text-red-700">
              <AlertTriangle className="mt-0.5 h-4 w-4 flex-none" />{error}
            </div>
          )}

          {(step === STEP.PICK || step === STEP.UPLOADING) && (
            <div className="flex flex-col items-center rounded-2xl border-2 border-dashed border-gray-300 bg-gray-50/60 px-6 py-12 text-center">
              {step === STEP.UPLOADING ? <Loader2 className="mb-3 h-9 w-9 animate-spin text-ios-blue" /> : <FileUp className="mb-3 h-9 w-9 text-gray-400" />}
              <p className="text-[15px] font-semibold text-gray-800">
                {step === STEP.UPLOADING ? '正在读取外部文档并与当前版本对齐...' : '选择在外部修改过的 Word 文档'}
              </p>
              <p className="mt-1 max-w-md text-[13px] leading-relaxed text-gray-500">
                导入后会与当前版本逐句对比，列出新增、删除和修改的内容。在确认之前不会保存，也不会调用模型。
              </p>
              <input ref={inputRef} type="file" accept=".docx" className="hidden"
                onChange={(event) => handleFile(event.target.files?.[0])} />
              <button type="button" disabled={step === STEP.UPLOADING} onClick={() => inputRef.current?.click()}
                className="mt-5 flex items-center gap-2 rounded-xl bg-ios-blue px-6 py-2.5 text-[14px] font-semibold text-white hover:bg-blue-600 disabled:opacity-50">
                选择 .docx 文件
              </button>
            </div>
          )}

          {step === STEP.PREVIEW && preview && (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-gray-200 px-3 py-2 text-[13px]">
                <span className="truncate text-gray-700" title={upload.filename}>外部文档：{upload.filename}</span>
                <button type="button" onClick={() => { discardUpload(); setPreview(null); setStep(STEP.PICK); }}
                  className="flex items-center gap-1 text-ios-blue hover:underline">
                  <RefreshCw className="h-3.5 w-3.5" />换一个文件
                </button>
              </div>

              <div className="flex flex-wrap items-center gap-2 text-[12px]">
                <span className="text-gray-500">与当前版本逐句对比：</span>
                <span className="text-blue-700">修改 {counts.modified}</span>
                <span className="text-emerald-700">新增 {counts.added}</span>
                <span className="text-red-700">删除 {counts.removed}</span>
                <span className="text-gray-500">相同 {counts.same}</span>
              </div>

              {preview.limited_blocks > 0 && (
                <p className="flex items-start gap-1.5 rounded-lg bg-amber-50 px-3 py-2 text-[12px] leading-relaxed text-amber-800">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 flex-none" />
                  外部文档里有一处大范围改写，无法逐句对应，这一部分按「整段删除 + 整段新增」显示。
                  {counts.modified === 0 ? '其余内容没有逐句的修改。' : '其余修改已逐句对应。'}
                </p>
              )}

              {changes.length === 0 ? (
                <p className="rounded-xl bg-gray-50 px-4 py-8 text-center text-[13px] text-gray-500">
                  外部文档与当前版本内容一致，没有差异。
                </p>
              ) : (
                <ul className="space-y-2">
                  {changes.map((row, index) => (
                    <li key={`${row.type}-${index}`}
                      className={`rounded-xl border p-3 ${
                        row.type === 'added' ? 'border-emerald-200 bg-emerald-50/60'
                          : row.type === 'removed' ? 'border-red-200 bg-red-50/60'
                            : 'border-blue-200 bg-blue-50/50'}`}>
                      <div className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold text-gray-500">
                        {row.type === 'added' && <Plus className="h-3 w-3 text-emerald-600" />}
                        {row.type === 'removed' && <Minus className="h-3 w-3 text-red-600" />}
                        {row.preserve ? '外部文件沿用原句，将保留当前改写' : { added: '新增', removed: '删除', modified: '修改' }[row.type]}
                      </div>
                      {row.old && (
                        <p className={`text-[13px] leading-relaxed ${row.type === 'removed' ? 'text-red-800 line-through decoration-red-300' : 'text-gray-600'}`}>
                          {row.preserve && '保留的改写：'}{row.old.text}
                        </p>
                      )}
                      {!row.preserve && row.type === 'modified' && <p className="my-1 text-center text-gray-400">↓</p>}
                      {row.new && (
                        <p className="text-[13px] leading-relaxed text-gray-900">{row.preserve && '外部原句：'}{row.new.text}</p>
                      )}
                    </li>
                  ))}
                </ul>
              )}

              <div className="rounded-xl border border-blue-100 bg-blue-50 p-3 text-[12px] leading-relaxed text-blue-900">
                <p className="font-semibold">导入后会发生什么</p>
                <ul className="mt-1 list-disc space-y-0.5 pl-4">
                  <li>外部文档会成为这份文档的一个新版本，它本身被原样保存，导出时以它为原件。</li>
                  <li>外部文件未改动的原句会保留当前版本已确认的修改。</li>
                  <li>外部文件另有改写时，采用外部文字，并在逐句历史中记录这次变化。</li>
                  <li>当前版本不会被改动，可以随时切回。</li>
                </ul>
              </div>

              <label className="block">
                <span className="mb-1 block text-[12px] font-medium text-gray-600">备注（可选，例如说明这次导入的来源）</span>
                <input type="text" maxLength={120} value={note} onChange={(event) => setNote(event.target.value)}
                  placeholder="例如：导师批注后发回的版本"
                  className="w-full rounded-xl bg-gray-50 px-3 py-2 text-[14px] outline-none focus:ring-2 focus:ring-ios-blue/20" />
              </label>
            </div>
          )}
        </div>

        {step === STEP.PREVIEW && (
          <div className="flex items-center justify-between gap-3 border-t border-gray-100 bg-gray-50/80 px-4 py-3">
            <span className="text-[12px] text-gray-500">{session.processing_mode === CNKI_REWRITE
              ? '确认后保存为新版本，保留已经改过的句子，按本地规则检查其余内容。'
              : '确认后才会保存为新版本；之后可为需要优化的句子生成建议。'}</span>
            <div className="flex items-center gap-2">
              <button type="button" onClick={close}
                className="rounded-xl bg-gray-100 px-4 py-2 text-[13px] font-semibold text-gray-700 hover:bg-gray-200">取消</button>
              <button type="button" onClick={confirm} disabled={step === STEP.SAVING || step === STEP.UPLOADING}
                className="flex items-center gap-1.5 rounded-xl bg-ios-blue px-5 py-2 text-[13px] font-semibold text-white hover:bg-blue-600 disabled:opacity-60">
                {step === STEP.SAVING && <Loader2 className="h-3.5 w-3.5 animate-spin" />}确认导入
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
