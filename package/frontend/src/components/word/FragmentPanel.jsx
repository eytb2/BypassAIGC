import React, { useEffect, useRef, useState } from 'react';
import { ChevronLeft, Loader2, X } from 'lucide-react';
import toast from 'react-hot-toast';
import { wordOptAPI } from '../../api';

export function SelectionMenu({ selection, locked, onAction, onClose, manualOnly }) {
  useEffect(() => {
    const close = e => { if (!e.target.closest?.('[data-word-menu]')) onClose(); };
    document.addEventListener('pointerdown', close);
    window.addEventListener('resize', onClose);
    return () => {
      document.removeEventListener('pointerdown', close);
      window.removeEventListener('resize', onClose);
    };
  }, [onClose]);

  return (
    <div data-word-menu role="group" aria-label="选中文字的操作"
      style={{ top: selection.y, left: selection.x }}
      onMouseDown={e => e.preventDefault()}
      className="fixed z-50 flex max-w-[96vw] items-center gap-1 rounded-xl border border-gray-200 bg-white p-1.5 text-xs font-medium shadow-lg">
      {!manualOnly && <button disabled={locked} onClick={() => onAction('suggest')}
        className="rounded-lg bg-ios-blue px-2 py-2 text-white disabled:opacity-40">生成降重建议</button>}
      <button onClick={() => onAction('review')} className="rounded-lg px-2 py-2 text-orange-700 hover:bg-orange-50">标记待复查</button>
      <button disabled={locked} onClick={() => onAction('manual')}
        className="rounded-lg px-2 py-2 hover:bg-gray-100 disabled:opacity-40">手动修改</button>
      <button aria-label="关闭划选菜单" onClick={onClose} className="p-1"><X size={14} /></button>
    </div>
  );
}

export default function FragmentPanel({ sessionId, fragment, onPreview, onClose, onNext, onSaved, onShowDoc, shortcutsDisabled, manualOnly }) {
  const { parts, index, mode, revision } = fragment;
  const part = parts[index];
  const [manual, setManual] = useState(mode === 'manual');
  const [draft, setDraft] = useState(part.text);
  const [selected, setSelected] = useState(null);
  const [options, setOptions] = useState([]);
  const [loading, setLoading] = useState(!manual);
  const [saving, setSaving] = useState(false);
  // 生成请求只跟随用户主动选择或换一批，修改备注不会重发或丢失已选方案。
  const [request, setRequest] = useState(manual ? null : { revision });
  const [error, setError] = useState('');
  const savingRef = useRef(false);
  const payload = { sentence_id: part.sentence_id, text: part.text, start: part.start, expect_revision: revision };

  useEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    setLoading(true);
    setError('');
    // StrictMode 的首次挂载会立即清理；取消后不再发出重复的生成请求。
    Promise.resolve().then(() => {
      if (!controller.signal.aborted) return wordOptAPI.fragmentSuggestions(sessionId, {
        sentence_id: part.sentence_id, text: part.text, start: part.start, expect_revision: request.revision,
      }, controller.signal);
    }).then(response => {
      if (!controller.signal.aborted) setOptions(response.data.suggestions);
    }).catch(err => {
      const detail = err.response?.data?.detail;
      if (!controller.signal.aborted) setError(typeof detail === 'string' ? detail : '生成失败，请重试');
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [request, sessionId, part]);

  const choose = option => {
    if (saving || loading) return;
    setSelected(option);
    setManual(false);
    onPreview(option?.text || null);
  };
  const regenerate = () => {
    choose(null);
    setOptions([]);
    setRequest({ revision });
  };
  const replacement = manual ? draft : selected?.text;
  const canSave = !loading && !saving && replacement?.trim() && replacement !== part.text;
  const save = async () => {
    if (!canSave || savingRef.current) return;
    savingRef.current = true;
    setSaving(true);
    try {
      const { data } = await wordOptAPI.applyFragment(sessionId, {
        ...payload, replacement, suggestion_id: manual ? null : selected.id,
      });
      onSaved(data);
      toast.success('已保存片段修改');
    } catch (err) {
      toast.error(err.response?.data?.detail || '未能保存，请重试');
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  };
  useEffect(() => {
    const keydown = event => {
      if (shortcutsDisabled || event.defaultPrevented || saving || event.isComposing || event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.key === 'Escape') {
        if (selected) choose(null); else onClose();
        return;
      }
      if (event.target.closest?.('input,textarea,[contenteditable=true]')) return;
      if (event.key === 'Enter' && event.target.closest?.('button')) return;
      if (event.key === 'Enter' && !event.repeat) save();
      if (['1', '2', '3'].includes(event.key) && options[event.key - 1]) choose(options[event.key - 1]);
      if (event.key.toLowerCase() === 'j' && !event.repeat) onNext();
    };
    window.addEventListener('keydown', keydown);
    return () => window.removeEventListener('keydown', keydown);
  });

  return (
    <>
      <div className="flex items-center justify-between border-b px-4 py-3">
        <button onClick={onShowDoc} className="flex items-center text-xs md:hidden"><ChevronLeft size={16}/>看文档</button>
        <h3 className="text-sm font-bold">片段修改 {parts.length > 1 && `· ${index + 1} / ${parts.length}`}</h3>
        <button disabled={saving} onClick={onClose} aria-label="退出片段修改"><X size={18}/></button>
      </div>
      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 text-sm">
        <div className="rounded-xl border border-orange-200 bg-orange-50 p-3">
          <div className="mb-1 text-xs font-semibold text-orange-700">手动指定 · 仅替换选中文字</div>
          <p className="whitespace-pre-wrap break-words leading-relaxed">{part.text}</p>
        </div>
        {parts.length > 1 && <p className="text-xs text-gray-500">选区跨句，逐句确认。跳过的片段保留原文。</p>}
        {loading ? <p className="flex items-center gap-2 text-gray-500"><Loader2 size={16} className="animate-spin"/>正在生成片段建议…</p> : (
          <>
            {error && <p role="alert" className="text-red-600">{error}</p>}
            {options.map((option, i) => (
              <button key={option.id} type="button" disabled={saving} aria-pressed={option === selected}
                onMouseDown={event => event.preventDefault()}
                onClick={() => choose(option)} className={`w-full rounded-xl border p-3 text-left leading-relaxed ${
                  option === selected ? 'border-blue-500 bg-blue-50 ring-2 ring-blue-100' : 'border-gray-200 hover:bg-gray-50'}`}>
                <span className="mb-1 block text-xs font-semibold text-ios-blue">方案 {i + 1} · {option.type || '改写'}</span>
                {option.text}
              </button>
            ))}
            <div className="flex justify-between text-xs text-ios-blue">
              {!manualOnly && <button disabled={saving} onClick={regenerate}>{request ? '换一批' : '生成降重建议'}</button>}
              {!manual && <button disabled={saving} onClick={() => {
                setDraft(selected?.text || part.text);
                choose(null);
                setManual(true);
              }}>手动修改</button>}
            </div>
            {manual && <textarea aria-label="片段替换文字" autoFocus rows={5} value={draft} disabled={saving}
              onChange={e => setDraft(e.target.value)} className="w-full rounded-xl border border-blue-300 p-3"/>}
          </>
        )}
      </div>
      <div className="space-y-3 border-t p-4 text-sm">
        {selected && <div role="status" className="flex justify-between text-xs text-blue-700">
          <span>正在预览方案 {selected.id} · 未保存</span>
          <button disabled={saving} onClick={() => choose(null)}>退出预览 (Esc)</button>
        </div>}
        <button onClick={save} disabled={!canSave} className="w-full rounded-xl bg-ios-blue py-3 font-semibold text-white disabled:opacity-40">
          {saving ? '正在保存…' : manual ? '保存片段修改' : '采纳所选方案'}
        </button>
        {index + 1 < parts.length && <button disabled={saving} className="w-full text-gray-600" onClick={onNext}>跳过，下一处</button>}
      </div>
    </>
  );
}
