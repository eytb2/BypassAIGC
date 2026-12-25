import axios from 'axios';

// API 基础路径配置
// 开发环境和生产环境都使用 /api 前缀
// 后端路由在 main.py 中以 /api 为前缀注册
const getBaseURL = () => {
  return '/api';
};

const api = axios.create({
  baseURL: getBaseURL(),
  timeout: 30000, // 默认30秒超时，各端点可单独覆盖
});

// 请求拦截器
api.interceptors.request.use(
  (config) => {
    const cardKey = localStorage.getItem('cardKey');
    if (cardKey) {
      config.params = {
        ...config.params,
        card_key: cardKey,
      };
    }
    return config;
  },
  (error) => {
    return Promise.reject(error);
  }
);

// 响应拦截器
api.interceptors.response.use(
  (response) => {
    return response;
  },
  (error) => {
    if (error.response?.status === 401) {
      localStorage.removeItem('cardKey');
      localStorage.removeItem('isAdmin');
      localStorage.removeItem('userEmail');
      window.location.href = '/';
    }
    return Promise.reject(error);
  }
);

// Admin API
export const adminAPI = {
  generateKeys: (data, password) =>
    api.post('/admin/generate-keys', data, {
      params: { admin_password: password },
    }),
  listUsers: (password) =>
    api.get('/admin/users', {
      params: { admin_password: password },
    }),
  deleteUser: (userId, password) =>
    api.delete(`/admin/users/${userId}`, {
      params: { admin_password: password },
    }),
  stopSession: (sessionId, password) =>
    api.post(`/admin/sessions/${sessionId}/stop`, null, {
      params: { admin_password: password },
    }),
  toggleUserActive: (userId, password) =>
    api.put(`/admin/users/${userId}/toggle-active`, null, {
      params: { admin_password: password },
    }),
};

// Prompts API
export const promptsAPI = {
  getSystemPrompts: () => api.get('/prompts/system'),
  getUserPrompts: (stage = null) =>
    api.get('/prompts/', {
      params: stage ? { stage } : {},
    }),
  createPrompt: (data) => api.post('/prompts/', data),
  updatePrompt: (promptId, data) => api.put(`/prompts/${promptId}`, data),
  deletePrompt: (promptId) => api.delete(`/prompts/${promptId}`),
  setDefaultPrompt: (promptId) =>
    api.post(`/prompts/${promptId}/set-default`),
};

// Optimization API
export const optimizationAPI = {
  startOptimization: (data) => api.post('/optimization/start', data, {
    timeout: 60000, // 启动任务延长到60秒超时
  }),
  getQueueStatus: (sessionId = null) =>
    api.get('/optimization/status', {
      params: sessionId ? { session_id: sessionId } : {},
      timeout: 10000, // 10秒超时
    }),
  listSessions: (email = null) => api.get('/optimization/sessions', {
    params: email ? { email } : {},
    timeout: 15000, // 15秒超时
  }),
  getSessionDetail: (sessionId) =>
    api.get(`/optimization/sessions/${sessionId}`, {
      timeout: 20000, // 20秒超时
    }),
  getSessionProgress: (sessionId) =>
    api.get(`/optimization/sessions/${sessionId}/progress`, {
      timeout: 10000, // 10秒超时
    }),
  getSessionChanges: (sessionId) =>
    api.get(`/optimization/sessions/${sessionId}/changes`, {
      timeout: 20000, // 20秒超时
    }),
  stopSession: (sessionId) =>
    api.post(`/optimization/sessions/${sessionId}/stop`, null, {
      timeout: 10000, // 10秒超时
    }),
  exportSession: (sessionId, confirmation) =>
    api.post(`/optimization/sessions/${sessionId}/export`, confirmation, {
      timeout: 30000, // 30秒超时
    }),
  deleteSession: (sessionId) =>
    api.delete(`/optimization/sessions/${sessionId}`, {
      timeout: 10000, // 10秒超时
    }),
  retryFailedSegments: (sessionId) =>
    api.post(`/optimization/sessions/${sessionId}/retry`, null, {
      timeout: 15000, // 15秒超时
    }),
  getStreamUrl: (sessionId) => {
    const cardKey = localStorage.getItem('cardKey');
    const baseUrl = api.defaults.baseURL || '/api';
    return `${baseUrl}/optimization/sessions/${sessionId}/stream?card_key=${encodeURIComponent(cardKey)}`;
  },
};

// Health API
export const healthAPI = {
  checkModels: () => api.get('/health/models', {
    timeout: 15000, // 15秒超时
  }),
};

// Word Formatter API
export const wordFormatterAPI = {
  // Usage info (shared with polishing)
  getUsage: () => api.get('/word-formatter/usage'),

  // Built-in Specs
  listSpecs: () => api.get('/word-formatter/specs'),
  getSpecSchema: () => api.get('/word-formatter/specs/schema'),
  validateSpec: (specJson) =>
    api.post('/word-formatter/specs/validate', null, {
      params: { spec_json: specJson },
    }),
  generateSpec: (requirements) =>
    api.post('/word-formatter/specs/generate', { requirements }, {
      timeout: 120000, // AI generation may take time
    }),

  // Saved Specs (user's custom specs)
  saveSpec: (name, specJson, description = null) =>
    api.post('/word-formatter/specs/save', {
      name,
      spec_json: specJson,
      description,
    }),
  listSavedSpecs: () => api.get('/word-formatter/specs/saved'),
  getSavedSpec: (specId) => api.get(`/word-formatter/specs/saved/${specId}`),
  deleteSavedSpec: (specId) => api.delete(`/word-formatter/specs/saved/${specId}`),

  // Format text
  formatText: (data) =>
    api.post('/word-formatter/format/text', data, {
      timeout: 60000,
    }),

  // Format file
  formatFile: (file, options = {}) => {
    const formData = new FormData();
    formData.append('file', file);
    return api.post('/word-formatter/format/file', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: options,
      timeout: 120000,
    });
  },

  // Jobs
  getJobStatus: (jobId) => api.get(`/word-formatter/jobs/${jobId}`),
  listJobs: (limit = 10) =>
    api.get('/word-formatter/jobs', { params: { limit } }),
  deleteJob: (jobId) => api.delete(`/word-formatter/jobs/${jobId}`),
  getJobReport: (jobId) => api.get(`/word-formatter/jobs/${jobId}/report`),

  // Download
  getDownloadUrl: (jobId) => {
    const cardKey = localStorage.getItem('cardKey');
    const baseUrl = api.defaults.baseURL || '/api';
    return `${baseUrl}/word-formatter/jobs/${jobId}/download?card_key=${cardKey}`;
  },

  // SSE stream URL
  getStreamUrl: (jobId) => {
    const cardKey = localStorage.getItem('cardKey');
    const baseUrl = api.defaults.baseURL || '/api';
    return `${baseUrl}/word-formatter/jobs/${jobId}/stream?card_key=${encodeURIComponent(cardKey)}`;
  },

  // Preprocess text
  preprocessText: (text, options = {}) =>
    api.post('/word-formatter/preprocess/text', {
      text,
      chunk_paragraphs: options.chunkParagraphs || 40,
      chunk_chars: options.chunkChars || 8000,
    }, {
      timeout: 60000,
    }),

  // Preprocess file
  preprocessFile: (file, options = {}) => {
    const formData = new FormData();
    formData.append('file', file);
    return api.post('/word-formatter/preprocess/file', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: {
        chunk_paragraphs: options.chunkParagraphs || 40,
        chunk_chars: options.chunkChars || 8000,
      },
      timeout: 120000,
    });
  },

  // Preprocess stream URL
  getPreprocessStreamUrl: (jobId) => {
    const cardKey = localStorage.getItem('cardKey');
    const baseUrl = api.defaults.baseURL || '/api';
    return `${baseUrl}/word-formatter/preprocess/${jobId}/stream?card_key=${encodeURIComponent(cardKey)}`;
  },

  // Get preprocess result
  getPreprocessResult: (jobId) =>
    api.get(`/word-formatter/preprocess/${jobId}/result`),

  // Delete preprocess job
  deletePreprocessJob: (jobId) =>
    api.delete(`/word-formatter/preprocess/${jobId}`),

  // ============ Format Check API (No AI Required) ============

  // Get paragraph types
  getFormatParagraphTypes: () =>
    api.get('/word-formatter/format-check/types'),

  // Check text format (synchronous)
  checkTextFormat: (text, mode = 'loose') =>
    api.post('/word-formatter/format-check/text', { text, mode }, {
      timeout: 30000,
    }),

  // Check file format (synchronous)
  checkFileFormat: (file, mode = 'loose') => {
    const formData = new FormData();
    formData.append('file', file);
    return api.post('/word-formatter/format-check/file', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: { mode },
      timeout: 60000,
    });
  },
};

// ============ Word Optimization API ============
export const wordOptAPI = {
  // options.precheck=true：只解析并在本人范围内做上传预检，不调用模型，由用户确认后再关联
  uploadDocx: (file, processingMode = 'paper_polish_enhance', cardKey = null, options = {}) => {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('processing_mode', processingMode);
    if (options.precheck) {
      formData.append('precheck', '1');
    }
    if (options.protectedTerms?.trim()) formData.append('protected_terms', options.protectedTerms);
    if (options.aiReview) formData.append('ai_review', '1');
    if (options.notesOnly) formData.append('notes_only', '1');
    if (options.aiRewrite) formData.append('ai_rewrite', '1');
    const effectiveKey = cardKey || localStorage.getItem('cardKey');
    if (effectiveKey) {
      formData.append('card_key_f', effectiveKey);
    }
    return api.post('/word-opt/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: {
        ...(effectiveKey ? { card_key: effectiveKey } : {}),
        processing_mode: processingMode,
      },
      timeout: 90000,
    });
  },
  getSession: (sessionId) => api.get(`/word-opt/session/${sessionId}`),
  retrySession: (sessionId) => api.post(`/word-opt/session/${sessionId}/retry`),
  getSessionProgress: (sessionId, since) => api.get(`/word-opt/session/${sessionId}/progress`, { params: { since } }),
  fragmentSuggestions: (sessionId, payload, signal) =>
    api.post(`/word-opt/session/${sessionId}/fragment/suggestions`, payload, { timeout: 60000, signal }),
  applyFragment: (sessionId, payload) =>
    api.post(`/word-opt/session/${sessionId}/fragment/apply`, payload),
  generateSuggestion: (sessionId, sentenceId, force = false) =>
    api.post(`/word-opt/session/${sessionId}/generate-suggestion`, { sentence_id: sentenceId, force }, { timeout: 60000 }),
  // expectRevision：页面最后读到的修订号；版本已被其他操作更新时后端返回 409，避免覆盖
  applySuggestion: (sessionId, sentenceId, selectedText, suggestionId, expectRevision = null) =>
    api.post(`/word-opt/session/${sessionId}/apply`, {
      sentence_id: sentenceId,
      selected_text: selectedText,
      suggestion_id: suggestionId,
      expect_revision: expectRevision,
    }),
  restoreSentence: (sessionId, sentenceId, expectRevision = null) =>
    api.post(`/word-opt/session/${sessionId}/restore`, {
      sentence_id: sentenceId,
      expect_revision: expectRevision,
    }),
  exportDocxUrl: (sessionId, includeReview = false) => {
    const cardKey = localStorage.getItem('cardKey');
    const params = new URLSearchParams();
    if (cardKey) params.set('card_key', cardKey);
    if (includeReview) params.set('include_review', 'true');
    return `/api/word-opt/session/${sessionId}/export?${params}`;
  },
  getDocxBlob: (sessionId) => api.get(`/word-opt/session/${sessionId}/docx`, { responseType: 'arraybuffer' }),
  batchApplyAll: (sessionId, expectRevision = null) =>
    api.post(`/word-opt/session/${sessionId}/apply-all`,
      { expect_revision: expectRevision }),
  listSessions: (email = null) => api.get('/word-opt/sessions', {
    params: email ? { email } : {},
  }),
  deleteSession: (sessionId) => api.delete(`/word-opt/session/${sessionId}`),
};

// ============ Word 文档工作台与内部版本 API ============
// 文档按用户下的稳定 document_id 归类，每个版本是一个独立的 Word 会话。
export const wordDocsAPI = {
  // 工作台：按文档归类展示的版本列表
  listDocuments: () => api.get('/word-docs/documents', { timeout: 30000 }),
  renameDocument: (documentId, name) =>
    api.patch(`/word-docs/documents/${documentId}`, { name }),

  // 上传确认关联：不传 documentId 表示作为新的独立文档；确认后才开始生成建议
  confirmLink: (sessionId, documentId = null, parentSessionId = null) =>
    api.post(`/word-docs/session/${sessionId}/link`,
      { document_id: documentId, parent_session_id: parentSessionId }),
  // 取消上传或改为打开已有版本时，删除这次上传产生的临时会话
  discardPrecheck: (sessionId) => api.post('/word-docs/precheck/discard', { session_id: sessionId }),

  // 手动关联到另一文档 / 解除关联
  moveSession: (sessionId, documentId, parentSessionId = null) =>
    api.post(`/word-docs/session/${sessionId}/move`,
      { document_id: documentId, parent_session_id: parentSessionId }),
  unlinkSession: (sessionId) => api.post(`/word-docs/session/${sessionId}/unlink`),

  // 版本信息：定稿锁定、查重率 / AIGC 率 / 备注 / 复查标记
  setLocked: (sessionId, locked, expectRevision = null) =>
    api.post(`/word-docs/session/${sessionId}/lock`, { locked, expect_revision: expectRevision }),
  updateMeta: (sessionId, meta, expectRevision = null) =>
    api.post(`/word-docs/session/${sessionId}/meta`, { ...meta, expect_revision: expectRevision }),

  // 从任意版本复制当前全文为新草稿；范围只决定重新生成哪些句子
  forkSession: (sessionId, scope, sentenceIds = null, label = null) =>
    api.post(`/word-docs/session/${sessionId}/fork`,
      { scope, sentence_ids: sentenceIds, label }, { timeout: 60000 }),

  // 逐句历史（scope=all 时包含同一文档其他版本中相同句子的历史）
  sentenceHistory: (sessionId, sentenceId, scope = 'all') =>
    api.get(`/word-docs/session/${sessionId}/history`, { params: { sentence_id: sentenceId, scope } }),
  // 采用历史记录中的某段旧文字
  adoptOldSentence: (sessionId, sentenceId, text, expectRevision = null) =>
    api.post(`/word-docs/session/${sessionId}/sentence/adopt-old`,
      { sentence_id: sentenceId, text, expect_revision: expectRevision }),

  // 任意两个版本的逐句对比（增删改）
  compareVersions: (sessionId, otherSessionId, importPreview = false) =>
    api.get(`/word-docs/session/${sessionId}/compare`, { params: { other: otherSessionId, import_preview: importPreview }, timeout: 30000 }),

  // 外部导入：外部文档先通过预检上传得到临时会话，再登记为同一文档下的新版本
  importDocument: (sourceSessionId, uploadSessionId, note = null) =>
    api.post('/word-docs/import',
      { source_session_id: sourceSessionId, upload_session_id: uploadSessionId, note }, { timeout: 60000 }),
  listImports: (sessionId) => api.get(`/word-docs/session/${sessionId}/imports`),
};

// 认证与卡密发放 API
export const authAPI = {
  sendCode: (email) => api.post('/auth/send-code', { email }),
  verifyCode: (email, code) => api.post('/auth/verify-code', { email, code }),
  verifyCardKey: (cardKey) => api.post('/admin/verify-card-key', { card_key: cardKey }),
};

export default api;
