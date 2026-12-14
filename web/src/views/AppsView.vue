<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { useRouter, useRoute } from 'vue-router';
import { api } from '@/api/client';
import type { Bot, KnowledgeBase, TaskType, IntentRecognitionMode, LLMModel, AggregationMode } from '@/api/types';
import { showToast } from '@/composables/useToast';
import { askConfirm } from '@/composables/useConfirm';
import BaseModal from '@/components/BaseModal.vue';

const MAX_INTENTS = 10;

interface WizardIntent {
  name: string;
  description: string;
  taskType: TaskType;
  systemPrompt: string;
  kbId: string;
  llmModelId: string;
  toolIds: string[];
  isFallback: boolean;
}

const router = useRouter();
const route = useRoute();
const bots = ref<Bot[]>([]);
const knowledgeBases = ref<KnowledgeBase[]>([]);
const llmModels = ref<LLMModel[]>([]);
const loading = ref(true);
const wizardStep = ref(1);
const wizardBusy = ref(false);
const editingIntentIndex = ref<number | null>(null);
const editingIntentDraft = ref<WizardIntent | null>(null);
const activeStep3Intent = ref(0);

const wizard = ref({
  name: '',
  description: '',
  intentMode: 'single' as IntentRecognitionMode,
  intentInstructions: '',
  aggregationMode: 'concatenate' as AggregationMode,
  agentRagEnabled: false,
  sensitiveWords: '',
  sensitiveInputPolicy: 'pass',
  sensitiveOutputPolicy: 'pass',
  intents: [] as WizardIntent[],
});

const wizardSteps = ['基本信息', '设置意图/场景', '任务处理逻辑', '其他设置'];

const wizardHint = computed(() => {
  switch (wizardStep.value) {
    case 1: return '第一步：创建对话机器人，填写名称与用途';
    case 2: return '第二步：设置 1-' + MAX_INTENTS + ' 种意图，每种填写分类名称与描述，由大模型做语义分类';
    case 3: return '第三步：为每个意图设置任务逻辑——RAG 知识库检索 或 直接大模型对话';
    default: return '第四步：确认配置并完成创建，之后可进入编辑器试运行与发布';
  }
});

function newIntent(): WizardIntent {
  return { name: '', description: '', taskType: 'chat', systemPrompt: '', kbId: '', llmModelId: '', toolIds: [], isFallback: false };
}

interface Tool {
  id: string;
  name: string;
  tool_type: string;
  description?: string;
}

const tools = ref<Tool[]>([]);

async function load(): Promise<void> {
  loading.value = true;
  try {
    const [botList, kbList, modelList, toolList] = await Promise.all([
      api<Bot[]>('/api/chatbots'),
      api<KnowledgeBase[]>('/api/knowledge-bases').catch(() => [] as KnowledgeBase[]),
      api<LLMModel[]>('/api/models?type=llm').catch(() => [] as LLMModel[]),
      api<Tool[]>('/api/tools').catch(() => [] as Tool[]),
    ]);
    bots.value = botList;
    knowledgeBases.value = kbList;
    llmModels.value = modelList;
    tools.value = toolList;
  } catch (error) {
    showToast(error instanceof Error ? error.message : '加载失败', 'error');
  } finally {
    loading.value = false;
  }
}

function resetWizard(): void {
  wizardStep.value = 1;
  const first = newIntent();
  first.isFallback = true;
  wizard.value = {
    name: '', description: '', intentMode: 'single', intentInstructions: '',
    aggregationMode: 'concatenate', agentRagEnabled: false, sensitiveWords: '',
    sensitiveInputPolicy: 'pass', sensitiveOutputPolicy: 'pass',
    intents: [first],
  };
  editingIntentIndex.value = null;
  editingIntentDraft.value = null;
}

function openWizard(): void {
  resetWizard();
  router.push('/create-app');
}

function closeWizard(): void {
  editingIntentIndex.value = null;
  editingIntentDraft.value = null;
  router.push('/apps');
}

function openEditIntent(index: number): void {
  editingIntentIndex.value = index;
  editingIntentDraft.value = { ...wizard.value.intents[index] };
}

function saveEditIntent(): void {
  if (editingIntentDraft.value && editingIntentIndex.value !== null) {
    if (editingIntentDraft.value.isFallback) {
      wizard.value.intents.forEach((i) => (i.isFallback = false));
    }
    wizard.value.intents[editingIntentIndex.value] = { ...editingIntentDraft.value };
  }
  editingIntentIndex.value = null;
  editingIntentDraft.value = null;
}

function cancelEditIntent(): void {
  editingIntentIndex.value = null;
  editingIntentDraft.value = null;
}

function addIntent(): void {
  if (wizard.value.intents.length >= MAX_INTENTS) {
    showToast(`最多只能设置 ${MAX_INTENTS} 种意图`, 'error');
    return;
  }
  wizard.value.intents.push(newIntent());
}

function removeIntent(index: number): void {
  wizard.value.intents.splice(index, 1);
}

function canAdvance(): boolean {
  if (wizardStep.value === 1 && !wizard.value.name.trim()) {
    showToast('请输入机器人名称', 'error');
    return false;
  }
  if (wizardStep.value === 2) {
    if (wizard.value.intents.length < 1) {
      showToast('至少设置一种意图', 'error');
      return false;
    }
    for (const [i, intent] of wizard.value.intents.entries()) {
      if (!intent.name.trim()) {
        showToast(`请填写第 ${i + 1} 个意图的分类名称`, 'error');
        return false;
      }
      if (!intent.description.trim()) {
        showToast(`请填写第 ${i + 1} 个意图的描述`, 'error');
        return false;
      }
    }
    const names = wizard.value.intents.map((i) => i.name.trim());
    if (new Set(names).size !== names.length) {
      showToast('意图名称不能重复', 'error');
      return false;
    }
    const fallbackCount = wizard.value.intents.filter((i) => i.isFallback).length;
    if (fallbackCount < 1) {
      showToast('请至少勾选一个"设为兜底场景"的意图', 'error');
      return false;
    }
    if (fallbackCount > 1) {
      showToast('只能有一个兜底场景', 'error');
      return false;
    }
  }
  if (wizardStep.value === 3) {
    for (const [i, intent] of wizard.value.intents.entries()) {
      if (intent.taskType === 'rag' && !intent.kbId) {
        showToast(`请为第 ${i + 1} 个意图选择知识库`, 'error');
        return false;
      }
    }
  }
  return true;
}

function nextStep(): void {
  if (canAdvance() && wizardStep.value < 4) wizardStep.value += 1;
}

function prevStep(): void {
  if (wizardStep.value > 1) wizardStep.value -= 1;
}

function jumpToStep(target: number): void {
  if (target <= wizardStep.value) {
    wizardStep.value = target;
    return;
  }
  // 向前跳：逐级校验
  for (let s = wizardStep.value; s < target; s++) {
    if (!canAdvanceAt(s)) {
      showToast(`请先完成第 ${s} 步的必填项`, 'error');
      return;
    }
  }
  wizardStep.value = target;
}

function canAdvanceAt(step: number): boolean {
  if (step === 1) return !!wizard.value.name.trim();
  if (step === 2) {
    if (wizard.value.intents.length < 1) return false;
    for (const i of wizard.value.intents) {
      if (!i.name.trim() || !i.description.trim()) return false;
    }
    const names = wizard.value.intents.map((i) => i.name.trim());
    if (new Set(names).size !== names.length) return false;
    const fc = wizard.value.intents.filter((i) => i.isFallback).length;
    if (fc !== 1) return false;
    return true;
  }
  if (step === 3) {
    return wizard.value.intents.every((i) => i.taskType !== 'rag' || !!i.kbId);
  }
  return true;
}

async function finishWizard(): Promise<void> {
  if (!canAdvance()) return;
  wizardBusy.value = true;
  try {
    const config = {
      intent_recognition_mode: wizard.value.intentMode,
      intent_instructions: wizard.value.intentInstructions,
      aggregation_mode: wizard.value.aggregationMode,
      agent_rag_enabled: wizard.value.agentRagEnabled,
      sensitive_words: wizard.value.sensitiveWords.split(',').map((w) => w.trim()).filter(Boolean),
      rag_preset: 'standard',
      model_rotation: 'none',
      model_failover: 'none',
      failure_policy: {
        rag: { action: 'none', retries: 0, fallback_msg: '' },
        tool: { action: 'none', retries: 0, fallback_msg: '' },
      },
      handoff_enabled: false,
      short_term_memory_enabled: true,
      long_term_memory_enabled: true,
      feedback_enabled: true,
      suggestion_enabled: true,
      sensitive_input_policy: wizard.value.sensitiveInputPolicy,
      sensitive_output_policy: wizard.value.sensitiveOutputPolicy,
      handoff_wait_time: 60,
    };
    const bot = await api<{ id: string }>('/api/chatbots', {
      method: 'POST',
      body: { name: wizard.value.name.trim(), description: wizard.value.description, config },
    });
    for (const intent of wizard.value.intents) {
      const body: Record<string, unknown> = {
        name: intent.name.trim(),
        description: intent.description.trim(),
        task_type: intent.taskType,
        system_prompt: intent.systemPrompt,
        is_fallback: intent.isFallback,
      };
      if (intent.taskType === 'rag') body.kb_id = intent.kbId;
      if (intent.llmModelId) body.llm_model_id = intent.llmModelId;
      const scene = await api<{ id: string }>(`/api/chatbots/${bot.id}/scenes`, { method: 'POST', body });
      for (const toolId of intent.toolIds) {
        await api(`/api/scenes/${scene.id}/tools`, {
          method: 'POST',
          body: { tool_id: toolId, enabled: true },
        });
      }
    }
    showToast('创建完成', 'success');
    router.push(`/apps/${bot.id}/config`);
  } catch (error) {
    showToast(error instanceof Error ? error.message : '创建失败', 'error');
  } finally {
    wizardBusy.value = false;
  }
}

async function removeBot(bot: Bot): Promise<void> {
  if (!await askConfirm(`确认删除「${bot.name}」？此操作不可恢复。`, '删除 ChatBot')) return;
  try {
    await api(`/api/chatbots/${bot.id}`, { method: 'DELETE' });
    showToast('已删除', 'success');
    await load();
  } catch (error) {
    showToast(error instanceof Error ? error.message : '删除失败', 'error');
  }
}

onMounted(() => {
  load();
  if (route.path === '/create-app') {
    resetWizard();
  }
});
</script>

<template>
  <div>
    <!-- === 列表页 === -->
    <template v-if="route.path === '/apps'">
      <div class="page-header between">
        <div>
          <h1>我的应用</h1>
          <p>共 {{ bots.length }} 个应用，点击卡片进入配置与发布</p>
        </div>
        <button class="btn btn-primary" @click="openWizard">+ 新建应用</button>
      </div>

      <div v-if="loading" class="card">加载中...</div>
      <div v-else-if="bots.length === 0" class="card empty">
        <div class="empty-title">还没有 ChatBot</div>
        <div class="mb-16">创建第一个机器人，几分钟内即可上线。</div>
        <button class="btn btn-primary" @click="openWizard">使用向导创建</button>
      </div>
      <div v-else class="app-grid">
        <div v-for="bot in bots" :key="bot.id" class="app-card">
          <div class="between">
            <div class="app-icon">{{ (bot.name || 'C').slice(0, 1) }}</div>
            <span class="badge" :class="'badge-' + bot.publish_status">{{ bot.publish_status }}</span>
          </div>
          <div class="app-name">{{ bot.name }}</div>
          <div class="app-desc">{{ bot.description || '暂无描述' }}</div>
          <div class="small muted">
            配置版本 v{{ bot.config_version || 1 }}
            <template v-if="bot.slug"> · /chat/{{ bot.slug }}</template>
          </div>
          <div class="app-actions">
            <button class="btn btn-primary btn-sm" @click="router.push(`/apps/${bot.id}/config`)">编辑</button>
            <button class="btn btn-outline btn-sm" @click="router.push(`/apps/${bot.id}/publish`)">发布</button>
            <button class="btn btn-outline btn-sm" @click="router.push(`/apps/${bot.id}/analytics`)">统计</button>
            <button class="btn btn-ghost btn-sm" @click="removeBot(bot)">删除</button>
          </div>
        </div>
      </div>
    </template>

    <!-- === 创建向导（内嵌页面） === -->
    <template v-else>
      <div class="page-header between">
        <div>
          <h1>ChatBot 创建向导</h1>
          <p>{{ wizardHint }}</p>
        </div>
        <button class="btn btn-ghost" @click="closeWizard()">← 返回列表</button>
      </div>

      <div class="card" style="padding:28px 36px">
        <div class="wizard-steps mb-24">
          <div
            v-for="(step, index) in wizardSteps"
            :key="step"
            class="wizard-step"
            :class="{ active: wizardStep === index + 1, done: wizardStep > index + 1 }"
            @click="jumpToStep(index + 1)"
          >{{ index + 1 }}. {{ step }}</div>
        </div>

        <template v-if="wizardStep === 1">
          <div class="form-item">
            <label class="form-label">机器人名称</label>
            <input v-model="wizard.name" class="input" placeholder="例如：售后客服助手" />
          </div>
          <div class="form-item">
            <label class="form-label">用途描述</label>
            <textarea v-model="wizard.description" class="textarea" placeholder="简单描述这个 ChatBot 的用途"></textarea>
          </div>
          <div class="form-item">
            <label class="form-label">意图识别模式</label>
            <label class="switch">
              <input v-model="wizard.intentMode" type="radio" name="wizardIntentMode" value="single" />
              单选互斥 —— 只识别一种意图
            </label>
            <label class="switch">
              <input v-model="wizard.intentMode" type="radio" name="wizardIntentMode" value="multi" />
              多选多命中 —— 可同时识别多种意图
            </label>
          </div>
          <div v-if="wizard.intentMode === 'multi'" class="form-item">
            <label class="form-label">多命中聚合方式</label>
            <select v-model="wizard.aggregationMode" class="select">
              <option value="concatenate">直接拼接</option>
              <option value="summarize">模型汇总</option>
            </select>
            <div class="form-hint">多选多命中模式下，多个意图分支的回答如何合并。</div>
          </div>
        </template>

        <template v-else-if="wizardStep === 2">
          <div class="form-item">
            <label class="form-label">分类指令（可选）</label>
            <textarea v-model="wizard.intentInstructions" class="textarea" style="min-height: 60px" placeholder="补充分类规则，例如：边界模糊时优先归到第一个意图"></textarea>
          </div>

          <div class="between mb-16 mt-16">
            <div class="small muted">已设置 {{ wizard.intents.length }} / {{ MAX_INTENTS }} 种意图</div>
            <button class="btn btn-outline btn-sm" :disabled="wizard.intents.length >= MAX_INTENTS" @click="addIntent">+ 添加意图</button>
          </div>

          <table class="table">
            <thead>
              <tr>
                <th style="width:48px">#</th>
                <th>分类名称</th>
                <th>描述预览</th>
                <th style="width:100px">兜底</th>
                <th style="width:140px">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(intent, index) in wizard.intents" :key="index">
                <td style="color:#9ca3af">{{ index + 1 }}</td>
                <td style="font-weight:600">{{ intent.name || '未命名' }}</td>
                <td class="small muted" style="max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{{ intent.description || '—' }}</td>
                <td>
                  <input
                    type="radio"
                    :name="`fallback-${wizardStep}`"
                    :checked="intent.isFallback"
                    @change="wizard.intents.forEach((i, j) => (i.isFallback = j === index))"
                  />
                </td>
                <td>
                  <button class="btn btn-ghost btn-sm" @click="openEditIntent(index)">编辑</button>
                  <button class="btn btn-ghost btn-sm" :disabled="wizard.intents.length <= 1" @click="removeIntent(index)">删除</button>
                </td>
              </tr>
            </tbody>
          </table>

          <BaseModal
            v-if="editingIntentIndex !== null && editingIntentDraft"
            :title="`编辑意图 ${editingIntentIndex + 1}`"
            confirm-text="保存"
            @close="cancelEditIntent()"
            @confirm="saveEditIntent()"
          >
            <div class="form-item">
              <label class="form-label">分类名称</label>
              <input v-model="editingIntentDraft.name" class="input" placeholder="例如：查订单" />
            </div>
            <div class="form-item">
              <label class="form-label">意图描述（分类依据）</label>
              <textarea v-model="editingIntentDraft.description" class="textarea" style="min-height: 80px" placeholder="例如：用户咨询订单状态、物流进度或下单结果"></textarea>
              <div class="form-hint">大模型根据这段描述做语义分类，描述越清晰越稳定。</div>
            </div>
          </BaseModal>
        </template>

        <template v-else-if="wizardStep === 3">
          <!-- 全局设置（共享顶部） -->
          <div class="card" style="box-shadow:none;margin-bottom:20px">
            <b style="font-size:14px;color:#374151">全局设置</b>
            <div class="mt-8">
              <label class="switch">
                <input v-model="wizard.agentRagEnabled" type="checkbox" /> 启用 Agent-RAG 多轮召回
              </label>
            </div>
          </div>

          <div style="display:flex;gap:24px">
            <!-- 左侧意图列表 -->
            <div style="width:200px;flex-shrink:0">
              <div class="small muted mb-8">选择意图编辑</div>
              <div
                v-for="(intent, index) in wizard.intents"
                :key="index"
                class="wizard-side-tab"
                :class="{ active: activeStep3Intent === index }"
                @click="activeStep3Intent = index"
              >
                <div style="font-size:12px;color:#9ca3af">意图 {{ index + 1 }}</div>
                <div style="font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
                  {{ intent.name || '未命名' }}
                </div>
                <div v-if="intent.isFallback" style="font-size:11px;color:#92400e;margin-top:2px">兜底场景</div>
              </div>
            </div>

            <!-- 右侧编辑表单 -->
            <div style="flex:1;min-width:0">
              <div v-if="wizard.intents[activeStep3Intent]" class="card" style="box-shadow:none">
                <div class="between mb-12">
                  <b style="font-size:15px">意图 {{ activeStep3Intent + 1 }}：{{ wizard.intents[activeStep3Intent].name }}</b>
                </div>
                <div class="form-item">
                  <label class="form-label">任务逻辑</label>
                  <label class="switch">
                    <input v-model="wizard.intents[activeStep3Intent].taskType" type="radio" :name="`taskType-${activeStep3Intent}`" value="chat" />
                    直接大模型对话 —— 按系统提示词直接生成回答
                  </label>
                  <label class="switch">
                    <input v-model="wizard.intents[activeStep3Intent].taskType" type="radio" :name="`taskType-${activeStep3Intent}`" value="rag" />
                    RAG 知识库检索 —— 先从知识库召回，再生成回答
                  </label>
                </div>
                <div v-if="wizard.intents[activeStep3Intent].taskType === 'rag'" class="form-item">
                  <label class="form-label">绑定知识库</label>
                  <select v-model="wizard.intents[activeStep3Intent].kbId" class="select">
                    <option value="">请选择知识库</option>
                    <option v-for="kb in knowledgeBases" :key="kb.id" :value="kb.id">{{ kb.name }}</option>
                  </select>
                </div>
                <div class="form-item">
                  <label class="form-label">系统提示词</label>
                  <textarea v-model="wizard.intents[activeStep3Intent].systemPrompt" class="textarea" style="min-height: 80px" placeholder="这一意图分支生成回答时使用的提示词"></textarea>
                </div>
                <div class="form-item">
                  <label class="form-label">绑定模型（可选）</label>
                  <select v-model="wizard.intents[activeStep3Intent].llmModelId" class="select">
                    <option value="">不选即沿用默认模型</option>
                    <option v-for="m in llmModels" :key="m.id" :value="m.id">{{ m.name }}</option>
                  </select>
                </div>
                <div class="form-item">
                  <label class="form-label">绑定工具（可选）</label>
                  <div v-if="tools.length === 0" class="small muted">暂无可绑定的工具，请先到「工具与 MCP」页面注册。</div>
                  <div v-else style="display:flex;flex-direction:column;gap:4px">
                    <label v-for="t in tools" :key="t.id" class="switch" style="margin-bottom:2px">
                      <input
                        type="checkbox"
                        :checked="wizard.intents[activeStep3Intent].toolIds.includes(t.id)"
                        @change="(e) => {
                          const arr = wizard.intents[activeStep3Intent].toolIds;
                          if ((e.target as HTMLInputElement).checked) arr.push(t.id);
                          else { const i = arr.indexOf(t.id); if (i >= 0) arr.splice(i, 1); }
                        }"
                      />
                      {{ t.name }} <span class="small muted">（{{ t.tool_type }}{{ t.description ? ' · ' + t.description : '' }}）</span>
                    </label>
                  </div>
                  <div class="form-hint">选择后，此意图分支在需要时会调用这些工具。</div>
                </div>
              </div>
            </div>
          </div>
        </template>

        <template v-else>
          <div class="card" style="box-shadow:none;margin-bottom:16px">
            <b style="font-size:14px;color:#374151">敏感词配置</b>
            <div class="form-item mt-8">
              <label class="form-label">敏感词（逗号分隔，可选）</label>
              <input v-model="wizard.sensitiveWords" class="input" placeholder="例如：退款、投诉" />
              <div class="form-hint">命中以下任意关键词时触发对应策略，不填则不做敏感处理。</div>
            </div>
            <div class="form-item">
              <label class="form-label">敏感输入策略</label>
              <select v-model="wizard.sensitiveInputPolicy" class="select">
                <option value="pass">无 — 不做处理，直接放行</option>
                <option value="block">拦截 — 命中敏感词直接返回拦截提示，不进入大模型</option>
                <option value="mask">遮挡/脱敏 — 将敏感词替换为 * 后再送入大模型</option>
              </select>
              <div class="form-hint">用户输入命中敏感词时如何处理。</div>
            </div>
            <div class="form-item">
              <label class="form-label">敏感输出策略</label>
              <select v-model="wizard.sensitiveOutputPolicy" class="select">
                <option value="pass">无 — 不做处理，直接返回</option>
                <option value="block">拦截 — 命中敏感词直接返回空，不发送给用户</option>
                <option value="mask">遮挡/脱敏 — 将敏感词替换为 * 后再发送</option>
              </select>
              <div class="form-hint">大模型输出命中敏感词时如何处理。</div>
            </div>
          </div>

          <div class="card" style="box-shadow:none">
            <b style="font-size:14px;color:#374151">配置预览</b>
            <div class="kv-row"><span class="kv-key">机器人名称</span><span>{{ wizard.name }}</span></div>
            <div class="kv-row"><span class="kv-key">意图数量</span><span>{{ wizard.intents.length }} 种</span></div>
            <div class="kv-row"><span class="kv-key">识别模式</span><span>{{ wizard.intentMode === 'multi' ? '多选多命中' : '单选互斥' }}</span></div>
            <div class="kv-row"><span class="kv-key">Agent-RAG</span><span>{{ wizard.agentRagEnabled ? '已启用' : '未启用' }}</span></div>
            <div class="kv-row"><span class="kv-key">敏感词</span><span>{{ wizard.sensitiveWords || '无' }}</span></div>
          </div>
        </template>

        <!-- 底部按钮栏 -->
        <div class="between mt-24 pt-16" style="border-top:1px solid #e5e7eb">
          <button v-if="wizardStep > 1" class="btn btn-outline" @click="prevStep">← 上一步</button>
          <div v-else></div>
          <div class="row" style="gap:8px">
            <button class="btn btn-ghost" @click="closeWizard()">取消</button>
            <button v-if="wizardStep < 4" class="btn btn-primary" @click="nextStep">下一步 →</button>
            <button v-else class="btn btn-primary" :disabled="wizardBusy" @click="finishWizard()">
              {{ wizardBusy ? '创建中...' : '✓ 完成创建' }}
            </button>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.wizard-side-tab {
  padding: 10px 12px;
  margin-bottom: 4px;
  border-radius: 8px;
  cursor: pointer;
  border: 1px solid transparent;
  transition: background 0.15s, border-color 0.15s;
}
.wizard-side-tab:hover {
  background: #f3f4f6;
}
.wizard-side-tab.active {
  background: #eff6ff;
  border-color: #2563eb;
}
</style>
