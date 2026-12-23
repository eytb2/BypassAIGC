import React, { useCallback, useEffect, useMemo, useState } from 'react';
import toast from 'react-hot-toast';
import { AlertTriangle, ChevronDown, ChevronRight, FileText, History, RefreshCw } from 'lucide-react';
import { wordDocsAPI } from '../../api';
import DocumentVersionsPanel from './DocumentVersionsPanel';

function formatTime(value) {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString();
}

/**
 * Word 文档历史：按用户下的稳定 document_id 归类展示，展开可见全部版本。
 *
 * props:
 * - active: 是否为当前显示的标签页（隐藏时不加载）
 * - processingIds: 正在后台处理的会话 id，用于提示进度
 * - onOpen(sessionId): 打开某个版本
 * - onChanged(): 文档数据变化后通知父级
 * - onCompare(document, sessionId): 发起版本对比
 * - onFork(sessionId): 在正文中选段后复制为新草稿
 */
export default function WordDocumentHistory({ active, processingIds = [], onOpen, onChanged, onCompare, onFork }) {
  const [documents, setDocuments] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [collapsed, setCollapsed] = useState(() => new Set());

  const load = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    try {
      const { data } = await wordDocsAPI.listDocuments();
      setDocuments(Array.isArray(data) ? data : []);
      setError('');
    } catch (err) {
      console.error('加载文档列表失败:', err);
      if (!quiet) setError(err.response?.data?.detail || '加载文档列表失败');
    } finally {
      if (!quiet) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (active) load();
  }, [active, load]);

  // 有版本正在后台处理时轮询刷新；refreshKey 让外部在数据变化后触发刷新。
  useEffect(() => {
    if (!active || processingIds.length === 0) return;
    const timer = setInterval(() => load(true), 3000);
    return () => clearInterval(timer);
  }, [active, processingIds.length, load]);

  const toggle = (documentId) => {
    setCollapsed((current) => {
      const next = new Set(current);
      if (next.has(documentId)) next.delete(documentId); else next.add(documentId);
      return next;
    });
  };

  const summary = useMemo(() => {
    const versions = documents.reduce((total, doc) => total + (doc.versions?.length || 0), 0);
    const locked = documents.reduce((total, doc) => total + doc.versions.filter((v) => v.locked).length, 0);
    return { documents: documents.length, versions, locked };
  }, [documents]);

  if (!active) return null;

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between px-3.5 py-2 text-[12px] text-gray-500">
        <span>
          {summary.documents} 份文档 · {summary.versions} 个版本
          {summary.locked > 0 && <> · {summary.locked} 个已定稿</>}
        </span>
        <button type="button" onClick={() => load()} disabled={loading}
          className="flex items-center gap-1 rounded-md px-1.5 py-0.5 hover:bg-gray-100 hover:text-gray-800 disabled:opacity-50">
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />刷新
        </button>
      </div>

      {error && (
        <div className="mx-3 mb-2 flex items-start gap-1.5 rounded-lg bg-red-50 px-3 py-2 text-[12px] text-red-700">
          <AlertTriangle className="mt-0.5 w-3.5 h-3.5 flex-none" />{error}
        </div>
      )}

      <div className="custom-scrollbar flex-1 space-y-3 overflow-y-auto p-3">
        {loading && documents.length === 0 ? (
          <div className="flex items-center justify-center py-12">
            <div className="w-6 h-6 border-2 border-ios-gray/30 border-t-ios-gray rounded-full animate-spin" />
          </div>
        ) : documents.length === 0 ? (
          <div className="space-y-2 py-12 text-center">
            <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-blue-50 text-ios-blue">
              <FileText className="w-6 h-6" />
            </div>
            <p className="text-sm text-ios-gray">还没有 Word 文档</p>
            <p className="text-[12px] text-ios-gray/80">上传 .docx 文件后，同一文稿的各个版本会归在同一份文档下。</p>
          </div>
        ) : (
          documents.map((doc) => {
            const isCollapsed = collapsed.has(doc.document_id);
            return (
              <div key={doc.document_id} className="rounded-xl border border-transparent">
                <button type="button" onClick={() => toggle(doc.document_id)} aria-expanded={!isCollapsed}
                  className="flex w-full items-center gap-1.5 rounded-lg px-1 py-1 text-left hover:bg-gray-50">
                  {isCollapsed ? <ChevronRight className="w-4 h-4 flex-none text-gray-400" /> : <ChevronDown className="w-4 h-4 flex-none text-gray-400" />}
                  <span className="min-w-0 flex-1 truncate text-[12px] font-semibold text-gray-700" title={doc.name}>
                    <History className="mr-1 inline h-3.5 w-3.5 text-ios-gray" />{doc.name}
                  </span>
                  <span className="flex-none text-[11px] text-ios-gray/70">{doc.versions?.length || 0} 个版本</span>
                </button>
                {!isCollapsed && (
                  <DocumentVersionsPanel
                    document={doc}
                    onOpen={onOpen}
                    onChanged={onChanged}
                    onCompare={(sessionId) => onCompare?.(doc, sessionId)}
                    onFork={onFork}
                    embedded
                  />
                )}
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
