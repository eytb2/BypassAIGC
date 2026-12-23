import React, { useMemo, useState } from 'react';
import toast from 'react-hot-toast';
import { ArrowRight, Download, FileText, Loader2, Minus, Plus, RefreshCw, X } from 'lucide-react';
import { wordDocsAPI } from '../../api';

function formatTime(value) {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString();
}

const TYPE_META = {
  same: { label: '相同', className: 'border-gray-100 bg-white' },
  modified: { label: '修改', className: 'border-blue-200 bg-blue-50/50' },
  added: { label: '新增', className: 'border-emerald-200 bg-emerald-50/60' },
  removed: { label: '删除', className: 'border-red-200 bg-red-50/60' },
};

function labelOf(version, index) {
  return version.label ? `第 ${index + 1} 版 · ${version.label}` : `第 ${index + 1} 版 · ${version.original_filename}`;
}

/**
 * 版本对比：选择同一文档中的另一个版本，逐句显示相同、修改、新增与删除。
 * 每个版本是独立的会话；要导出某个历史版本，打开它后使用原有的导出即可。
 *
 * props:
 * - document: 文档（含全部版本）
 * - sessionId: 发起对比的版本（作为较新的一方）
 * - onClose(): 关闭
 */
export default function VersionCompareDialog({ document: doc, sessionId, onClose }) {
  const versions = doc.versions || [];
  const currentIndex = versions.findIndex((version) => version.session_id === sessionId);
  const current = versions[currentIndex];
  const [otherId, setOtherId] = useState(() => {
    // 默认与上一个版本比较；没有上一个版本时选第一个可比较的版本。
    const previous = currentIndex > 0 ? versions[currentIndex - 1] : versions.find((v) => v.session_id !== sessionId);
    return previous?.session_id || '';
  });
  const [result, setResult] = useState(null);
  const [loading, setLoading] = useState(false);
  const [filter, setFilter] = useState('changes');
  const [error, setError] = useState('');

  const otherIndex = versions.findIndex((version) => version.session_id === otherId);

  const compare = async (targetId = otherId) => {
    if (!targetId || targetId === sessionId) return;
    setLoading(true);
    setError('');
    try {
      const { data } = await wordDocsAPI.compareVersions(sessionId, targetId);
      setResult(data);
    } catch (err) {
      console.error('版本对比失败:', err);
      setError(err.response?.data?.detail || '对比失败，请稍后重试');
      setResult(null);
    } finally {
      setLoading(false);
    }
  };

  const rows = useMemo(() => {
    const all = result?.rows || [];
    if (!result) return [];
    if (otherIndex > currentIndex) {
      // 用户把“较旧”的一方选成了位置靠后的版本：按时间顺序显示，旧内容在左、新内容在右。
      return all.map((row) => ({
        ...row,
        type: row.type === 'added' ? 'removed' : row.type === 'removed' ? 'added' : row.type,
        old: row.new,
        new: row.old,
      }));
    }
    return all;
  }, [result, otherIndex, currentIndex]);

  const visible = filter === 'all' ? rows : rows.filter((row) => row.type !== 'same');
  const counts = result?.counts || { same: 0, modified: 0, added: 0, removed: 0 };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4 backdrop-blur-sm" role="dialog" aria-modal="true">
      <div className="flex h-[85vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-gray-100 bg-white shadow-2xl">
        <div className="flex items-center justify-between border-b border-gray-100 bg-gray-50/80 px-4 py-3">
          <div className="min-w-0">
            <h3 className="text-[15px] font-bold text-gray-900">版本对比</h3>
            <p className="truncate text-[12px] text-gray-500">{doc.name}</p>
          </div>
          <button type="button" onClick={onClose} className="rounded-lg p-1.5 text-gray-400 hover:bg-gray-200/60 hover:text-gray-700" title="关闭">
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2 border-b border-gray-100 px-4 py-3">
          <select value={otherId} onChange={(event) => setOtherId(event.target.value)}
            className="max-w-[260px] rounded-lg border border-gray-200 bg-white px-2 py-1.5 text-[13px] text-gray-800">
            {versions.map((version, index) => (
              version.session_id === sessionId ? null : (
                <option key={version.session_id} value={version.session_id}>{labelOf(version, index)}</option>
              )
            ))}
          </select>
          <button type="button" onClick={() => compare()} disabled={loading || !otherId}
            className="flex items-center gap-1.5 rounded-lg bg-ios-blue px-3 py-1.5 text-[13px] font-semibold text-white hover:bg-blue-600 disabled:opacity-50">
            {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}开始对比
          </button>
          <span className="text-[12px] text-gray-400">
            对比方向：{otherIndex >= 0 ? labelOf(versions[otherIndex], otherIndex) : ''}
            <ArrowRight className="mx-1 inline h-3 w-3" />
            {labelOf(current, currentIndex)}
          </span>
        </div>

        {result && (
          <div className="flex flex-wrap items-center gap-2 border-b border-gray-100 px-4 py-2 text-[12px]">
            <button type="button" onClick={() => setFilter('changes')}
              className={`rounded-full px-2.5 py-0.5 font-medium ${filter === 'changes' ? 'bg-gray-800 text-white' : 'bg-gray-100 text-gray-600 hover:bg-gray-200'}`}>
              只看变化
            </button>
            <button type="button" onClick={() => setFilter('all')}
              className={`rounded-full px-2.5 py-0.5 font-medium ${filter === 'all' ? 'bg-gray-800 text-white' : 'bg-gray-100 text-gray-600 hover:bg-gray-200'}`}>
              全部句子
            </button>
            <span className="ml-auto flex items-center gap-3 text-gray-500">
              <span className="text-blue-700">修改 {counts.modified}</span>
              <span className="text-emerald-700">新增 {counts.added}</span>
              <span className="text-red-700">删除 {counts.removed}</span>
              <span>相同 {counts.same}</span>
            </span>
          </div>
        )}

        {error && <div className="px-4 py-2 text-[13px] text-red-600">{error}</div>}

        <div className="custom-scrollbar flex-1 overflow-y-auto px-4 py-3">
          {!result && !loading && !error && (
            <p className="py-10 text-center text-[13px] text-gray-500">选择一个版本，然后点击“开始对比”。</p>
          )}
          {result && visible.length === 0 && (
            <p className="py-10 text-center text-[13px] text-gray-500">这两个版本之间没有差异。</p>
          )}
          <ul className="space-y-2">
            {visible.map((row, index) => {
              const meta = TYPE_META[row.type] || TYPE_META.same;
              return (
                <li key={`${row.type}-${index}`} className={`rounded-xl border p-3 ${meta.className}`}>
                  <div className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold text-gray-500">
                    {row.type === 'added' && <Plus className="h-3 w-3 text-emerald-600" />}
                    {row.type === 'removed' && <Minus className="h-3 w-3 text-red-600" />}
                    {meta.label}
                  </div>
                  {row.old && (
                    <p className={`text-[13px] leading-relaxed ${row.type === 'removed' ? 'text-red-800 line-through decoration-red-300' : 'text-gray-600'}`}>
                      {row.old.text}
                    </p>
                  )}
                  {row.type === 'modified' && <ArrowRight className="my-1 h-3.5 w-3.5 text-gray-400" />}
                  {row.new && (
                    <p className={`text-[13px] leading-relaxed ${row.type === 'added' ? 'font-medium text-emerald-900' : 'text-gray-900'}`}>
                      {row.new.text}
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        </div>

        <div className="flex items-center justify-between gap-3 border-t border-gray-100 bg-gray-50/80 px-4 py-3">
          <span className="text-[12px] text-gray-500">要导出某个历史版本，打开它后使用“导出 Word”。</span>
          <div className="flex items-center gap-2">
            {otherIndex >= 0 && (
              <button type="button" onClick={() => window.open(`/word-session/${otherId}`, '_blank')}
                className="flex items-center gap-1.5 rounded-xl bg-gray-100 px-3 py-2 text-[13px] font-medium text-gray-700 hover:bg-gray-200">
                <FileText className="h-4 w-4" />打开{labelOf(versions[otherIndex], otherIndex)}
              </button>
            )}
            <button type="button" onClick={() => window.open(`/api/word-opt/session/${sessionId}/export?card_key=${encodeURIComponent(localStorage.getItem('cardKey') || '')}`)}
              className="flex items-center gap-1.5 rounded-xl bg-ios-blue px-4 py-2 text-[13px] font-semibold text-white hover:bg-blue-600">
              <Download className="h-4 w-4" />导出当前对比的版本
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
