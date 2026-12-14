<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { api } from '@/api/client';
import type { KnowledgeBase, Bot } from '@/api/types';
import { showToast } from '@/composables/useToast';
import { askConfirm } from '@/composables/useConfirm';
import BaseModal from '@/components/BaseModal.vue';

const route = useRoute();
const router = useRouter();

const knowledgeBases = ref<KnowledgeBase[]>([]);
const bots = ref<Bot[]>([]);
const documents = ref<Array<Record<string, unknown>>>([]);
const jobs = ref<Array<Record<string, unknown>>>([]);
const showJobHistory = ref(false);
const jobHistoryDoc = ref<Record<string, unknown> | null>(null);
function openJobHistory(doc: Record<string, unknown>): void {
  jobHistoryDoc.value = doc;
  showJobHistory.value = true;
}
function getJobsForDoc(docId: string): Array<Record<string, unknown>> {
  return jobs.value.filter(j => String(j.doc_id) === docId);
}
const loading = ref(true);
const uploading = ref(false);
const uploadPreset = ref('standard');
const fileInput = ref<HTMLInputElement | null>(null);
const uploadResults = ref<Array<{ name: string; ok: boolean; error?: string }>>([]);

const detailTab = ref<'documents' | 'settings' | 'debug'>('documents');
const showImport = ref(false);

// 新建知识库
const showCreate = ref(false);
const createName = ref('');
const createDesc = ref('');
const createScope = ref<'all' | 'admin' | 'private'>('all');

const chunks = ref<Array<Record<string, unknown>>>([]);
const showChunks = ref(false);

// 重命名
const showRename = ref(false);
const renameDocId = ref('');
const renameName = ref('');

// 设置页（rag_config_json 扁平化）
const kbName = ref('');
const kbDescription = ref('');
const ragPreset = ref('standard');
const chunkSize = ref(500);
const chunkOverlap = ref(50);
const topK = ref(5);

// 调试
const debugExpanded = ref(false);
const debugBotId = ref('');
const debugMessage = ref('');
const debugResult = ref<Record<string, unknown> | null>(null);
const debugging = ref(false);

const activeKbId = computed(() => route.params.id as string | undefined);
const isDetail = computed(() => !!activeKbId.value);
const activeKb = computed(() =>
  knowledgeBases.value.find((k) => k.id === activeKbId.value),
);

async function loadKbs(): Promise<void> {
  loading.value = true;
  try {
    const [kbData, botData] = await Promise.all([
      api<KnowledgeBase[]>('/api/knowledge-bases'),
      api<Bot[]>('/api/chatbots'),
    ]);
    knowledgeBases.value = kbData;
    bots.value = botData;
    if (!debugBotId.value && botData.length) debugBotId.value = botData[0].id;
    if (activeKbId.value) {
      await loadDocuments();
      applyKbConfig();
    }
  } catch (error) {
    showToast(error instanceof Error ? error.message : '加载失败', 'error');
  } finally {
    loading.value = false;
  }
}

function applyKbConfig(): void {
  kbName.value = (activeKb.value as any)?.name || '';
  kbDescription.value = (activeKb.value as any)?.description || '';
  const cfg = (activeKb.value as any)?.rag_config_json;
  if (cfg) {
    ragPreset.value = cfg.preset || 'standard';
    chunkSize.value = cfg.chunk_size ?? 500;
    chunkOverlap.value = cfg.chunk_overlap ?? 50;
    topK.value = cfg.top_k ?? 5;
    uploadPreset.value = ragPreset.value;
  }
}

async function loadDocuments(): Promise<void> {
  if (!activeKbId.value) {
    documents.value = [];
    jobs.value = [];
    return;
  }
  try {
    const result = await api<{ documents: Array<Record<string, unknown>>; jobs: Array<Record<string, unknown>> }>(
      `/api/rag-documents/${activeKbId.value}`,
    );
    documents.value = result.documents || [];
    jobs.value = result.jobs || [];
  } catch (error) {
    showToast(error instanceof Error ? error.message : '文档加载失败', 'error');
  }
}

function openDetail(kbId: string): void {
  router.push(`/knowledge/${kbId}`);
}

function goToList(): void {
  debugExpanded.value = false;
  router.push('/knowledge');
}

async function removeKb(kb: KnowledgeBase): Promise<void> {
  if (!await askConfirm(`确认删除知识库「${kb.name}」及其全部文档？`, '删除知识库')) return;
  try {
    await api(`/api/knowledge-bases/${kb.id}`, { method: 'DELETE' });
    if (activeKbId.value === kb.id) goToList();
    else await loadKbs();
    showToast('已删除', 'success');
  } catch (error) {
    showToast(error instanceof Error ? error.message : '删除失败', 'error');
  }
}

async function toggleKb(kb: KnowledgeBase): Promise<void> {
  const action = kb.is_enabled ? '停用' : '启用';
  if (!await askConfirm(
    `确认${action}知识库「${kb.name}」？${kb.is_enabled ? '停用后该知识库的索引保留不再参与召回，可随时重新启用。' : ''}`,
    action + '知识库',
  )) return;
  try {
    const result = await api<{ is_enabled: boolean }>(`/api/knowledge-bases/${kb.id}/toggle`, { method: 'POST' });
    kb.is_enabled = result.is_enabled;
    showToast(result.is_enabled ? '已启用，索引可用于召回' : '已停用，索引保留但不参与召回', 'success');
  } catch (error) {
    showToast(error instanceof Error ? error.message : '操作失败', 'error');
  }
}

async function createKb(): Promise<void> {
  if (!createName.value.trim()) {
    showToast('请输入知识库名称', 'error');
    return;
  }
  try {
    await api('/api/knowledge-bases', {
      method: 'POST',
      body: {
        name: createName.value.trim(),
        description: createDesc.value.trim(),
        access_scope: createScope.value,
      },
    });
    showCreate.value = false;
    createName.value = '';
    createDesc.value = '';
    await loadKbs();
    showToast('知识库已创建', 'success');
  } catch (error) {
    showToast(error instanceof Error ? error.message : '创建失败', 'error');
  }
}

async function uploadFiles(): Promise<void> {
  const files = Array.from(fileInput.value?.files ?? []);
  if (files.length === 0 || !activeKbId.value) {
    showToast('请选择文件', 'error');
    return;
  }
  uploading.value = true;
  uploadResults.value = [];
  try {
    const formData = new FormData();
    files.forEach((f) => formData.append('files', f));
    const result = await api<{ ok_count: number; fail_count: number; results: Array<{ name: string; ok: boolean; error?: string }> }>(
      `/api/knowledge-bases/${activeKbId.value}/import?preset=${uploadPreset.value}`,
      { method: 'POST', body: formData },
    );
    uploadResults.value = result.results || [];
    if (fileInput.value) fileInput.value.value = '';
    await loadDocuments();
    if (result.fail_count > 0) {
      showToast(`${result.fail_count} 个失败，详见弹窗`, 'error');
    } else {
      showImport.value = false;
      showToast(`${result.ok_count} 个导入完成`, 'success');
    }
  } catch (error) {
    showToast(error instanceof Error ? error.message : '导入失败', 'error');
  } finally {
    uploading.value = false;
  }
}

function statusBadge(status: string): { label: string; bg: string; color: string } {
  const map: Record<string, { label: string; bg: string; color: string }> = {
    queued: { label: '队列中', bg: '#fef3c7', color: '#b45309' },
    parsing: { label: '解析中', bg: '#dbeafe', color: '#1d4ed8' },
    embedding: { label: '向量化', bg: '#ede9fe', color: '#6d28d9' },
    indexing: { label: '索引中', bg: '#dbeafe', color: '#1d4ed8' },
    completed: { label: '已索引', bg: '#dcfce7', color: '#15803d' },
    failed: { label: '失败', bg: '#fee2e2', color: '#b91c1c' },
  };
  return map[status] || { label: status, bg: '#f3f4f6', color: '#6b7280' };
}

async function openRename(doc: Record<string, unknown>): Promise<void> {
  renameDocId.value = String(doc.id);
  renameName.value = String(doc.name);
  showRename.value = true;
}

async function saveRename(): Promise<void> {
  if (!renameName.value.trim()) return;
  try {
    await api(`/api/rag-documents/${renameDocId.value}`, {
      method: 'PUT',
      body: { name: renameName.value.trim() },
    });
    showRename.value = false;
    await loadDocuments();
    showToast('已重命名', 'success');
  } catch (error) {
    showToast(error instanceof Error ? error.message : '失败', 'error');
  }
}

async function toggleDocument(doc: Record<string, unknown>): Promise<void> {
  const action = doc.is_enabled ? '停用' : '启用';
  if (!await askConfirm(
    `确认${action}文档「${doc.name}」？${doc.is_enabled ? '停用后索引保留但不参与召回，可随时重新启用。' : ''}`,
    action + '文档',
  )) return;
  try {
    const result = await api<{ is_enabled: boolean }>(`/api/rag-documents/${doc.id}/toggle`, { method: 'POST' });
    doc.is_enabled = result.is_enabled;
    showToast(result.is_enabled ? '已启用文档' : '已停用文档', 'success');
  } catch (error) {
    showToast(error instanceof Error ? error.message : '操作失败', 'error');
  }
}

async function deleteDocument(doc: Record<string, unknown>): Promise<void> {
  if (!await askConfirm(`删除文档「${doc.name}」及其索引数据？`, '删除文档')) return;
  try {
    await api(`/api/rag-documents/${doc.id}`, { method: 'DELETE' });
    await loadDocuments();
    showToast('已删除', 'success');
  } catch (error) {
    showToast(error instanceof Error ? error.message : '删除失败', 'error');
  }
}

async function reindexDocument(docId: string): Promise<void> {
  try {
    await api(`/api/rag-documents/${docId}/reindex?preset=${uploadPreset.value}`, { method: 'POST' });
    await loadDocuments();
    showToast('已重新索引', 'success');
  } catch (error) {
    showToast(error instanceof Error ? error.message : '重建失败', 'error');
  }
}

async function previewChunks(docId: string): Promise<void> {
  try {
    chunks.value = await api(`/api/rag-documents/${docId}/chunks`);
    showChunks.value = true;
  } catch (error) {
    showToast(error instanceof Error ? error.message : '预览失败', 'error');
  }
}

async function saveKbInfo(): Promise<void> {
  if (!activeKbId.value) return;
  if (!kbName.value.trim()) {
    showToast('请输入知识库名称', 'error');
    return;
  }
  try {
    await api(`/api/knowledge-bases/${activeKbId.value}`, {
      method: 'PUT',
      body: {
        name: kbName.value.trim(),
        description: kbDescription.value.trim(),
      },
    });
    await loadKbs(); // 同步列表与详情页的名称/描述
    showToast('基本信息已保存', 'success');
  } catch (error) {
    showToast(error instanceof Error ? error.message : '保存失败', 'error');
  }
}

async function saveSettings(): Promise<void> {
  if (!activeKbId.value) return;
  try {
    await api(`/api/knowledge-bases/${activeKbId.value}`, {
      method: 'PUT',
      body: {
        rag_config_json: {
          preset: ragPreset.value,
          chunk_size: chunkSize.value,
          chunk_overlap: chunkOverlap.value,
          top_k: topK.value,
        },
      },
    });
    await loadDocuments(); // 重刷（后端 List 已更新 rag_config_json）
    showToast('设置已保存', 'success');
  } catch (error) {
    showToast(error instanceof Error ? error.message : '保存失败', 'error');
  }
}

async function debugRetrieve(): Promise<void> {
  if (!debugBotId.value || !debugMessage.value.trim()) {
    showToast('请选择应用并输入查询', 'error');
    return;
  }
  debugging.value = true;
  try {
    debugResult.value = await api('/api/rag/debug', {
      method: 'POST',
      body: {
        bot_id: debugBotId.value,
        message: debugMessage.value,
        kb_id: activeKbId.value || undefined,
      },
    });
  } catch (error) {
    showToast(error instanceof Error ? error.message : '调试失败', 'error');
  } finally {
    debugging.value = false;
  }
}

watch(() => route.params.id, (id) => {
  if (id) {
    void loadKbs(); // 拉取列表后 applyKbConfig 填充名称/描述，并内部刷新文档
  }
}, { immediate: false });

onMounted(loadKbs);
</script>

<template>
  <div>
    <!-- === 列表页 === -->
    <template v-if="!isDetail">
      <div class="page-header between">
        <div>
          <h1>知识库</h1>
          <p>共 {{ knowledgeBases.length }} 个知识库，点击进入文档管理与召回调试</p>
        </div>
        <button class="btn btn-primary" @click="showCreate = true">+ 新建知识库</button>
      </div>

      <div v-if="loading" class="card">加载中...</div>
      <div v-else-if="knowledgeBases.length === 0" class="card empty">
        <div class="empty-title">还没有知识库</div>
        <div class="mb-16">创建知识库并导入文档后，即可在意图分支中启用 RAG 检索回答。</div>
        <button class="btn btn-primary" @click="showCreate = true">+ 新建知识库</button>
      </div>
      <div v-else class="app-grid">
        <div
          v-for="kb in knowledgeBases"
          :key="kb.id"
          class="app-card"
          :class="{ 'kb-disabled': !kb.is_enabled }"
          @click="openDetail(kb.id)"
        >
          <div class="app-card-title">
            📚 {{ kb.name }}
            <span
              class="badge kb-state-badge"
              :style="kb.is_enabled
                ? { background: '#dcfce7', color: '#15803d' }
                : { background: '#f3f4f6', color: '#6b7280' }"
            >{{ kb.is_enabled ? '已启用' : '已停用' }}</span>
          </div>
          <div class="app-card-desc small muted">{{ kb.description || '暂无描述' }}</div>
          <div class="app-actions" @click.stop>
            <button class="btn btn-primary btn-sm" @click="openDetail(kb.id)">编辑</button>
          </div>
        </div>
      </div>
    </template>

    <!-- === 详情页 === -->
    <template v-else>
      <div class="page-header between">
        <div>
          <div class="row" style="gap: 8px; align-items: center">
            <button class="btn btn-ghost btn-sm" @click="goToList()">← 返回列表</button>
            <h1 style="margin: 0">
              📚 {{ activeKb?.name || '知识库详情' }}
              <span
                v-if="activeKb"
                class="badge kb-state-badge"
                :style="activeKb.is_enabled
                  ? { background: '#dcfce7', color: '#15803d' }
                  : { background: '#f3f4f6', color: '#6b7280' }"
              >{{ activeKb.is_enabled ? '已启用' : '已停用' }}</span>
            </h1>
          </div>
          <p class="muted small" style="margin-top: 4px">{{ activeKb?.description || '暂无描述' }}</p>
        </div>
        <div class="row" style="gap: 8px">
          <button v-if="activeKb" class="btn btn-outline" @click="toggleKb(activeKb)">
            {{ activeKb.is_enabled ? '停用' : '启用' }}
          </button>
          <button v-if="activeKb" class="btn btn-outline" style="color: #b91c1c" @click="removeKb(activeKb)">删除</button>
          <button class="btn btn-primary" @click="debugExpanded = !debugExpanded">
            {{ debugExpanded ? '收起调试' : '召回调试' }}
          </button>
        </div>
      </div>

      <div class="kb-detail-layout">
        <div class="kb-detail-main">
      <!-- 详情页 tab 切换 -->
      <div class="tabs" style="margin-bottom: 16px">
        <button
          v-for="t in [{k:'settings',l:'知识库设置'},{k:'documents',l:'文档管理'}]"
          :key="t.k"
          class="tab"
          :class="{ active: detailTab === t.k }"
          @click="detailTab = t.k as any"
        >{{ t.l }}</button>
      </div>

      <div v-if="loading" class="card">加载中...</div>
      <template v-else>
        <!-- ======= 文档管理 tab ======= -->
        <template v-if="detailTab === 'documents'">
          <div class="card">
            <div class="between">
              <div class="card-title" style="margin: 0">文档列表（{{ documents.length }} 个）</div>
              <button class="btn btn-primary btn-sm" @click="showImport = true">+ 导入文档</button>
            </div>
            <div v-if="documents.length === 0" class="empty small">暂无文档，导入开始第一个吧</div>
            <div
              v-for="doc in documents"
              :key="String(doc.id)"
              :class="{ 'kb-disabled': doc.is_enabled === false }"
              style="border-bottom: 1px solid var(--border); padding: 14px 0"
            >
              <div class="between">
                <div style="flex: 1">
                  <div class="row" style="gap: 10px; align-items: center">
                    <span style="font-weight: 600">{{ doc.name }}</span>
                    <span
                      class="badge"
                      :style="{ background: statusBadge(String(doc.status)).bg, color: statusBadge(String(doc.status)).color }"
                    >{{ statusBadge(String(doc.status)).label }}</span>
                    <span
                      class="badge"
                      :style="doc.is_enabled === false
                        ? { background: '#f3f4f6', color: '#6b7280' }
                        : { background: '#dcfce7', color: '#15803d' }"
                    >{{ doc.is_enabled === false ? '已停用' : '已启用' }}</span>
                  </div>
                  <div class="small muted" style="margin-top: 4px">
                    {{ doc.format }} · {{ doc.chunk_count || 0 }} 分块 · {{ doc.size ? (Number(doc.size) / 1024).toFixed(1) + ' KB' : '' }}
                  </div>
                  <div v-if="String(doc.status) === 'failed' && (doc.error || doc.error == null)" class="small" style="color:#b91c1c; margin-top: 4px">
                    {{ doc.error || '处理失败' }}
                  </div>
                </div>
                <div class="row" style="gap: 6px">
                  <button
                    class="btn btn-ghost btn-sm"
                    :style="doc.is_enabled === false ? 'color:#15803d' : ''"
                    @click="toggleDocument(doc)"
                  >{{ doc.is_enabled === false ? '启用' : '停用' }}</button>
                  <button class="btn btn-ghost btn-sm" @click="openRename(doc)">重命名</button>
                  <button class="btn btn-ghost btn-sm" @click="previewChunks(String(doc.id))">分块</button>
                  <button class="btn btn-ghost btn-sm" @click="openJobHistory(doc)">索引记录</button>
                  <button class="btn btn-ghost btn-sm" @click="reindexDocument(String(doc.id))">重建</button>
                  <button class="btn btn-ghost btn-sm" style="color:#b91c1c" @click="deleteDocument(doc)">删除</button>
                </div>
              </div>
            </div>
          </div>
        </template>

        <!-- ======= 设置 tab ======= -->
        <template v-else-if="detailTab === 'settings'">
          <div class="card">
            <div class="card-title">基本信息</div>
            <p class="muted small mb-16">知识库名称与描述</p>
            <div class="form-item">
              <label class="form-label">知识库名称</label>
              <input v-model="kbName" class="input" />
            </div>
            <div class="form-item">
              <label class="form-label">知识库描述</label>
              <textarea v-model="kbDescription" class="textarea" placeholder="这个知识库收录什么内容"></textarea>
            </div>
            <button class="btn btn-primary" @click="saveKbInfo">保存基本信息</button>
          </div>

          <div class="card mt-16">
            <div class="card-title">检索参数</div>
            <p class="muted small mb-16">调整分块与召回参数，新参数将在下次重建索引时生效</p>
            <div class="settings-grid">
              <div class="form-item">
                <label class="form-label">分块策略预设</label>
                <select v-model="ragPreset" class="select">
                  <option value="standard">标准</option>
                  <option value="deep">深度（重排）</option>
                  <option value="fast">快速</option>
                </select>
              </div>
              <div class="form-item">
                <label class="form-label">召回数量（top_k）</label>
                <input v-model.number="topK" type="number" class="input" min="1" max="50" />
                <div class="form-hint">每次召回取最相关的前 N 个片段</div>
              </div>
              <div class="form-item">
                <label class="form-label">分块大小（chunk_size）</label>
                <input v-model.number="chunkSize" type="number" class="input" min="100" max="4000" />
                <div class="form-hint">单块包含的最大字符数</div>
              </div>
              <div class="form-item">
                <label class="form-label">重叠大小（chunk_overlap）</label>
                <input v-model.number="chunkOverlap" type="number" class="input" min="0" max="500" />
                <div class="form-hint">相邻块之间重叠的字符数，保证语义连续</div>
              </div>
            </div>
            <button class="btn btn-primary" style="margin-top: 16px" @click="saveSettings">保存设置</button>
          </div>

        </template>

        <!-- === 导入文档弹窗 === -->
        <BaseModal
          v-if="showImport"
          title="导入文档"
          wide
          :loading="uploading"
          confirm-text="导入并索引"
          @close="showImport = false"
          @confirm="uploadFiles"
        >
          <div class="form-item">
            <label class="form-label">RAG 预设</label>
            <select v-model="uploadPreset" class="select">
              <option value="standard">标准（chunk 500 / top 5）</option>
              <option value="deep">深度（chunk 300 / top 10 / 重排）</option>
              <option value="fast">快速（chunk 800 / top 3）</option>
            </select>
            <div class="form-hint">同一批导入的文档使用同一预设</div>
          </div>
          <div class="form-item">
            <label class="form-label">选择文件（可多选）</label>
            <input
              ref="fileInput"
              type="file"
              class="input"
              multiple
              accept=".txt,.md,.pdf,.docx,.html,.htm,.csv,.xlsx,.pptx"
            />
            <div class="form-hint">支持 TXT / MD / PDF / DOCX / HTML / CSV / XLSX / PPTX，一次可选多个</div>
          </div>

          <!-- 批量导入结果 -->
          <div v-if="uploadResults.length > 0" class="mt-16">
            <div class="small muted mb-8">导入结果（{{ uploadResults.filter(r=>r.ok).length }} 成功 / {{ uploadResults.filter(r=>!r.ok).length }} 失败）</div>
            <div v-for="(r, i) in uploadResults" :key="i" class="kv-row" :style="r.ok ? '' : 'color:#b91c1c'">
              <span>{{ r.ok ? '✓' : '✗' }} {{ r.name }}</span>
              <span class="small">{{ r.ok ? '' : r.error }}</span>
            </div>
          </div>
        </BaseModal>
      </template>
        </div>

        <!-- 右侧召回调试栏（参考编辑器试运行面板） -->
        <aside v-show="debugExpanded" class="card debug-panel">
          <header class="debug-header" @click="debugExpanded = false">
            <span>召回调试</span>
            <span class="small muted">▼ 收起</span>
          </header>
          <div class="debug-body">
            <p class="muted small mb-16">输入一条用户问题，查看当前知识库的召回片段与得分</p>
            <div class="form-item">
              <label class="form-label">应用</label>
              <select v-model="debugBotId" class="select">
                <option v-for="bot in bots" :key="bot.id" :value="bot.id">{{ bot.name }}</option>
              </select>
            </div>
            <div class="form-item">
              <label class="form-label">查询文本</label>
              <textarea v-model="debugMessage" class="textarea" placeholder="输入一条用户问题，查看召回片段与得分"></textarea>
            </div>
            <button class="btn btn-primary" :disabled="debugging" @click="debugRetrieve">
              {{ debugging ? '检索中...' : '开始调试' }}
            </button>
            <div v-if="debugResult" class="card mt-16" style="padding: 12px; background: #f9fafb">
              <pre style="white-space: pre-wrap; font-size: 12px; max-height: 360px; overflow: auto; margin: 0">{{ JSON.stringify(debugResult, null, 2) }}</pre>
            </div>
          </div>
        </aside>
      </div>
    </template>

    <!-- === 新建知识库弹窗 === -->
    <BaseModal
      v-if="showCreate"
      title="新建知识库"
      confirm-text="创建"
      @close="showCreate = false"
      @confirm="createKb"
    >
      <div class="form-item">
        <label class="form-label">知识库名称</label>
        <input v-model="createName" class="input" placeholder="例如：产品手册" />
      </div>
      <div class="form-item">
        <label class="form-label">描述（可选）</label>
        <textarea v-model="createDesc" class="textarea" placeholder="这个知识库收录什么内容"></textarea>
      </div>
      <div class="form-item">
        <label class="form-label">访问范围</label>
        <select v-model="createScope" class="select">
          <option value="all">全部成员</option>
          <option value="admin">仅管理员</option>
          <option value="private">仅自己</option>
        </select>
      </div>
    </BaseModal>

    <!-- === 重命名弹窗 === -->
    <BaseModal
      v-if="showRename"
      title="重命名文档"
      confirm-text="保存"
      @close="showRename = false"
      @confirm="saveRename"
    >
      <div class="form-item">
        <label class="form-label">文档名称</label>
        <input v-model="renameName" class="input" />
      </div>
    </BaseModal>

    <!-- === 分块预览弹窗 === -->
    <BaseModal v-if="showChunks" title="分块预览" wide hide-footer @close="showChunks = false">
      <div v-for="chunk in chunks" :key="String(chunk.index)" class="card mb-8" style="padding: 12px">
        <div class="small muted mb-8">块 #{{ chunk.index }} · {{ chunk.length }} 字符</div>
        <div class="small" style="white-space: pre-wrap">{{ chunk.text }}</div>
      </div>
    </BaseModal>

    <!-- === 索引记录弹窗 === -->
    <BaseModal
      v-if="showJobHistory && jobHistoryDoc"
      :title="`索引记录 · ${String(jobHistoryDoc.name)}`"
      wide
      hide-footer
      @close="showJobHistory = false"
    >
      <div class="small muted mb-16">{{ getJobsForDoc(String(jobHistoryDoc.id)).length }} 次执行</div>
      <div v-if="!getJobsForDoc(String(jobHistoryDoc.id)).length" class="small muted">
        暂无索引记录（每次「导入并索引」会生成一条执行流水）
      </div>
      <div v-for="job in getJobsForDoc(String(jobHistoryDoc.id))" :key="String(job.id)" class="kv-row" style="align-items: flex-start">
        <div style="flex: 1">
          <div>
            {{ job.action }} · {{ job.preset }}
            <span v-if="job.created_at" class="small muted" style="margin-left: 8px">{{ String(job.created_at).slice(0, 19).replace('T', ' ') }}</span>
          </div>
          <div v-if="String(job.status) === 'failed' && job.error" class="small" style="color:#b91c1c; margin-top: 4px">
            {{ job.error }}
          </div>
        </div>
        <span class="badge">{{ job.status }}</span>
      </div>
    </BaseModal>
  </div>
</template>

<style scoped>
.tabs {
  display: flex;
  gap: 4px;
  margin-bottom: 16px;
  border-bottom: 1px solid #e5e7eb;
}
.tab {
  padding: 10px 18px;
  font-size: 14px;
  font-weight: 500;
  color: #6b7280;
  background: none;
  border: none;
  border-bottom: 2px solid transparent;
  cursor: pointer;
  transition: color 0.15s, border-color 0.15s;
}
.tab:hover {
  color: #111827;
}
.tab.active {
  color: #2563eb;
  border-bottom-color: #2563eb;
}

.kb-state-badge {
  margin-left: 8px;
  vertical-align: middle;
  font-weight: 400;
}
.app-card.kb-disabled {
  opacity: 0.65;
}
.settings-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 16px;
}
.settings-grid .form-item {
  margin-bottom: 0;
}
@media (max-width: 720px) {
  .settings-grid {
    grid-template-columns: 1fr;
  }
}

/* 详情页：主内容 + 右侧调试栏 */
.kb-detail-layout {
  display: flex;
  align-items: flex-start;
  gap: 16px;
}
.kb-detail-main {
  flex: 1;
  min-width: 0;
}
.debug-panel {
  width: 360px;
  flex-shrink: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  max-height: calc(100vh - 120px);
  overflow: hidden;
  position: sticky;
  top: 16px;
}
.debug-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 16px;
  border-bottom: 1px solid var(--border);
  font-weight: 600;
  cursor: pointer;
  user-select: none;
  flex-shrink: 0;
}
.debug-body {
  padding: 16px;
  overflow-y: auto;
  min-height: 0;
}
@media (max-width: 1280px) {
  .debug-panel { width: 320px; }
}
@media (max-width: 980px) {
  .kb-detail-layout { flex-direction: column; }
  .debug-panel { width: 100%; position: static; max-height: none; }
}
</style>
