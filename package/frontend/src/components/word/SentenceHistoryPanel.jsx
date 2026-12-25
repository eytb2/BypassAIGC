import React, { useEffect, useState } from 'react';
import toast from 'react-hot-toast';
import { Check, ChevronDown, ChevronUp, Clock, History, Loader2, RotateCcw } from 'lucide-react';
import { wordDocsAPI } from '../../api';

const METHOD_LABELS = {
  cnki_rewrite: '知网降重 · 自动改写',
  review_alternative: '确认替代表达',
  adopt: '采纳建议',
  manual: '手动修改',
  restore: '恢复原文',
  batch: '批量采纳',
  adopt_old: '采用旧版本文字',
  import: '外部导入',
};

function formatTime(value) {
  if (!value) return '';
  const date = new Date(/(Z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : value + 'Z');
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString();
}

/**
 * 句子修改历史：每次修改的前文、后文、方式与时间。
 *
 * - scope=version：只看当前版本；scope=all：连同同一文档其他版本中相同句子的历史（跨版本逐句历史）。
 * - “采用”会把某条记录的后文设为当前内容，并留下一条新的历史记录。
 *
 * props:
 * - sessionId: 当前版本
 * - sentenceId: 当前选中的句子
 * - revision: 当前版本的修订号，用于防止覆盖其他操作的修改
 * - onChanged(session): 采用旧句后，用返回的会话更新页面
 */
export default function SentenceHistoryPanel({ sessionId, sentenceId, revision, locked, onChanged }) {
  const [scope, setScope] = useState('version');
  const [entries, setEntries] = useState([]);
  const [loading, setLoading] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [busyId, setBusyId] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    setEntries([]);
    setError('');
    if (!sentenceId) return;
    setLoading(true);
    wordDocsAPI.sentenceHistory(sessionId, sentenceId, scope)
      .then(({ data }) => {
        if (active) setEntries(Array.isArray(data?.history) ? data.history : []);
      })
      .catch((err) => {
        if (active) setError(err.response?.data?.detail || '读取历史失败');
      })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [sessionId, sentenceId, scope, revision]);

  const adopt = async (entry) => {
    setBusyId(entry.id);
    try {
      const { data } = await wordDocsAPI.adoptOldSentence(sessionId, sentenceId, entry.after, revision);
      toast.success('已采用这条历史记录中的文字');
      onChanged?.(data);
    } catch (err) {
      toast.error(err.response?.data?.detail || '采用失败');
    } finally {
      setBusyId(null);
    }
  };

  if (!sentenceId) return null;

  return (
    <div className="rounded-xl border border-gray-200 bg-white">
      <button type="button" onClick={() => setExpanded((value) => !value)} aria-expanded={expanded}
        className="flex w-full items-center justify-between gap-2 px-3.5 py-2.5 text-left">
        <span className="flex items-center gap-1.5 text-[13px] font-bold text-gray-800">
          <History className="h-3.5 w-3.5 text-ios-blue" />
          修改历史
          {entries.length > 0 && <span className="rounded-full bg-gray-100 px-1.5 py-0.5 text-[11px] font-medium text-gray-500">{entries.length}</span>}
        </span>
        {expanded ? <ChevronUp className="h-4 w-4 text-gray-400" /> : <ChevronDown className="h-4 w-4 text-gray-400" />}
      </button>

      {expanded && (
        <div className="border-t border-gray-100 px-3.5 pb-3 pt-2.5">
          <div className="mb-2 flex items-center gap-2 text-[12px]">
            <span className="text-gray-500">范围</span>
            <div className="flex rounded-lg bg-gray-100 p-0.5 font-medium">
              <button type="button" onClick={() => setScope('version')}
                className={`rounded-md px-2 py-0.5 ${scope === 'version' ? 'bg-white text-black shadow-xs font-semibold' : 'text-gray-500'}`}>
                本版本
              </button>
              <button type="button" onClick={() => setScope('all')}
                className={`rounded-md px-2 py-0.5 ${scope === 'all' ? 'bg-white text-ios-blue shadow-xs font-semibold' : 'text-gray-500'}`}>
                跨版本
              </button>
            </div>
            <span className="text-[11px] text-gray-400">跨版本包含同一文档其他版本中这句话的修改记录</span>
          </div>

          {error && <p className="text-[12px] text-red-600">{error}</p>}
          {loading ? (
            <div className="flex justify-center py-4"><Loader2 className="h-5 w-5 animate-spin text-ios-blue" /></div>
          ) : entries.length === 0 ? (
            <p className="py-3 text-center text-[12px] text-gray-500">这句话还没有修改记录。</p>
          ) : (
            <ol className="space-y-2">
              {[...entries].reverse().map((entry) => (
                <li key={entry.id} className="rounded-lg border border-gray-100 bg-gray-50/60 p-2.5">
                  <div className="mb-1 flex items-center justify-between gap-2 text-[11px] text-gray-500">
                    <span className="flex items-center gap-1">
                      <span className="rounded bg-blue-50 px-1.5 py-0.5 font-medium text-ios-blue">
                        {entry.method === 'cnki_rewrite' && entry.origin === 'ai'
                          ? '知网降重 · AI 上下文改写' : METHOD_LABELS[entry.method] || entry.method}
                      </span>
                      {entry.version_number && (
                        <span className="rounded bg-gray-200/70 px-1.5 py-0.5">第 {entry.version_number} 版</span>
                      )}
                    </span>
                    <span className="flex items-center gap-1">
                      <Clock className="h-3 w-3" />{formatTime(entry.at)}
                    </span>
                  </div>
                  <p className="text-[12px] leading-relaxed text-gray-500 line-through decoration-gray-300">{entry.before}</p>
                  <p className="mt-0.5 text-[13px] leading-relaxed text-gray-900">{entry.after}</p>
                  <div className="mt-1.5 flex justify-end">
                    <button type="button" disabled={locked || Boolean(busyId)} title={locked ? "已定稿，请复制为新草稿后再采用" : undefined} onClick={() => adopt(entry)}
                      className="flex items-center gap-1 rounded-lg px-2 py-1 text-[12px] font-medium text-ios-blue hover:bg-blue-50 disabled:opacity-50">
                      {busyId === entry.id ? <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        : entry.method === 'restore' ? <RotateCcw className="h-3.5 w-3.5" /> : <Check className="h-3.5 w-3.5" />}
                      采用这段文字
                    </button>
                  </div>
                </li>
              ))}
            </ol>
          )}
        </div>
      )}
    </div>
  );
}
