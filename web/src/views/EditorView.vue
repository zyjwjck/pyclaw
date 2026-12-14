<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { api } from '@/api/client';
import type {
  Bot, Scene, LLMModel, KnowledgeBase, Tool, ChatMessage, BotVersion,
  TaskType, IntentRecognitionMode, AggregationMode,
} from '@/api/types';
import { showToast } from '@/composables/useToast';
import { askConfirm } from '@/composables/useConfirm';
import BaseModal from '@/components/BaseModal.vue';

const MAX_INTENTS = 10;
const wizardSteps = ['基本信息', '设置意图/场景', '任务处理逻辑', '其他设置'];

interface ToolFailurePolicy {
  action: string;
  retries: number;
  fallback_msg: string;
  idempotent?: boolean;
}

interface SceneToolBinding {
  id: string;
  tool_id: string;
  name?: string;
  method?: string;
  enabled?: boolean;
  failure_policy?: Partial<ToolFailurePolicy>;
}

interface EditorIntent {
  key: string;
  id: string | null;
  name: string;
  description: string;
  taskType: TaskType;
  systemPrompt: string;
  kbId: string;
  llmModelId: string;
  isFallback: boolean;
  toolIds: string[];
  bindings: SceneToolBinding[];
}

const route = useRoute();
const router = useRouter();
const botId = computed(() => String(route.params.botId));

const loading = ref(true);
const saving = ref(false);
const bot = ref<Bot | null>(null);
const models = ref<LLMModel[]>([]);
const knowledgeBases = ref<KnowledgeBase[]>([]);
const tools = ref<Tool[]>([]);
const intents = ref<EditorIntent[]>([]);
const removedSceneIds = ref<string[]>([]);
const extraConfig = ref<Record<string, unknown>>({});

// 版本管理（手动归档，草稿保存不再自动建版本）
const showVersionManager = ref(false);
const versions = ref<BotVersion[]>([]);
const versionLoading = ref(false);
const showArchive = ref(false);
const archiveNote = ref('');
const archiving = ref(false);
const editingVersion = ref<BotVersion | null>(null);
const editNote = ref('');
const editConfig = ref('');
const editScenes = ref('');
const savingVersion = ref(false);
const compareA = ref('');
const compareB = ref('');
const compareResult = ref<Record<string, unknown> | null>(null);
const comparing = ref(false);

const editStep = ref(1);
const activeStep3Intent = ref(0);
const editingIntentIndex = ref<number | null>(null);
const editingIntentDraft = ref<EditorIntent | null>(null);
let intentKeySeed = 0;

const form = ref({
  name: '',
  description: '',
  intentMode: 'single' as IntentRecognitionMode,
  intentInstructions: '',
  aggregationMode: 'concatenate' as AggregationMode,
  ragPreset: 'standard',
  contextStrategy: 'none',
  primaryModel: '',
  backupModel: '',
  charUpgradeModel: '',
  ragFailureAction: 'none',
  ragRetries: 0,
  ragFallbackMsg: '',
  toolFailureAction: 'none',
  toolRetries: 0,
  toolFallbackMsg: '',
  shortTermMemory: true,
  longTermMemory: true,
  longTermEveryTurns: 5,
  feedbackEnabled: true,
  suggestionEnabled: true,
  handoffEnabled: false,
  handoffWaitTime: 60,
  handoffKeywords: '',
  handoffSceneIds: [] as string[],
  handoffLowConfidence: true,
  handoffThreshold: 0.6,
  maxQueueSeconds: 300,
  handoffQueueMessage: '',
  handoffTimeoutMessage: '',
  workStart: '09:00',
  workEnd: '18:00',
  workTimezone: 'Asia/Shanghai',
  outsidePolicy: 'bot_continues',
  sensitiveWords: '',
  sensitiveInputPolicy: 'pass',
  sensitiveOutputPolicy: 'pass',
  sensitiveWordCollections: [] as string[],
});

interface SensitiveWordCollection {
  id: string;
  name: string;
  words: string[];
  word_count: number;
}

const collections = ref<SensitiveWordCollection[]>([]);

const trialMessages = ref<ChatMessage[]>([]);
const trialInput = ref('');
const trialLoading = ref(false);
const trialDebug = ref('');
const trialExpanded = ref(true);

const stepHint = computed(() => {
  switch (editStep.value) {
    case 1: return '第一步：修改机器人名称、用途与意图识别模式';
    case 2: return '第二步：维护意图分类名称、描述与兜底场景';
    case 3: return '第三步：为每个意图配置任务逻辑、模型、知识库与工具';
    default: return '第四步：配置模型策略、失败策略、记忆、反馈、人工接管等设置，统一保存';
  }
});

function newIntent(): EditorIntent {
  intentKeySeed += 1;
  return {
    key: `new-${Date.now()}-${intentKeySeed}`,
    id: null,
    name: '',
    description: '',
    taskType: 'chat',
    systemPrompt: '',
    kbId: '',
    llmModelId: '',
    isFallback: false,
    toolIds: [],
    bindings: [],
  };
}

async function load(showLoading = true): Promise<void> {
  if (showLoading) loading.value = true;
  try {
    const [botData, sceneData, modelData, kbData, toolData, collectionData] = await Promise.all([
      api<Bot>(`/api/chatbots/${botId.value}`),
      api<Scene[]>(`/api/chatbots/${botId.value}/scenes`),
      api<LLMModel[]>('/api/models?type=llm'),
      api<KnowledgeBase[]>('/api/knowledge-bases'),
      api<Tool[]>('/api/tools'),
      api<SensitiveWordCollection[]>('/api/sensitive-word-collections').catch(() => []),
    ]);
    collections.value = collectionData;

    const loadedIntents = await Promise.all(sceneData.map(async (scene) => {
      let bindings: SceneToolBinding[] = [];
      try {
        bindings = await api<SceneToolBinding[]>(`/api/scenes/${scene.id}/tools`);
      } catch {
        bindings = [];
      }
      return {
        key: scene.id,
        id: scene.id,
        name: scene.name || '',
        description: scene.description || '',
        taskType: (scene.task_type || 'chat') as TaskType,
        systemPrompt: scene.system_prompt || '',
        kbId: scene.kb_id || '',
        llmModelId: scene.llm_model_id || '',
        isFallback: !!scene.is_fallback,
        toolIds: bindings.filter((b) => b.enabled !== false).map((b) => b.tool_id),
        bindings,
      } satisfies EditorIntent;
    }));

    bot.value = botData;
    models.value = modelData;
    knowledgeBases.value = kbData;
    tools.value = toolData;
    intents.value = loadedIntents;
    removedSceneIds.value = [];

    const rawConfig = botData.draft_config || botData.config || {};
    const legacyMulti = Boolean(
      rawConfig.allow_multi_intent || rawConfig.allow_multi_scene || rawConfig.allow_multi_task
    );
    extraConfig.value = { ...rawConfig };
    form.value = {
      name: botData.name || '',
      description: botData.description || '',
      intentMode: rawConfig.intent_recognition_mode || (legacyMulti ? 'multi' : 'single'),
      intentInstructions: String(rawConfig.intent_instructions || ''),
      aggregationMode: (rawConfig.aggregation_mode as AggregationMode) || 'concatenate',
      ragPreset: String(rawConfig.rag_preset || 'standard'),
      contextStrategy: String(rawConfig.context_strategy
        || (rawConfig.model_rotation === 'char_based' ? '230k' : 'none')),
      primaryModel: String(rawConfig.primary_model || ''),
      backupModel: String(rawConfig.backup_model || ''),
      charUpgradeModel: String(rawConfig.char_upgrade_model || ''),
      ragFailureAction: String((rawConfig.failure_policy as any)?.rag?.action || 'none'),
      ragRetries: Number((rawConfig.failure_policy as any)?.rag?.retries ?? 0),
      ragFallbackMsg: String((rawConfig.failure_policy as any)?.rag?.fallback_msg || ''),
      toolFailureAction: String((rawConfig.failure_policy as any)?.tool?.action || 'none'),
      toolRetries: Number((rawConfig.failure_policy as any)?.tool?.retries ?? 0),
      toolFallbackMsg: String((rawConfig.failure_policy as any)?.tool?.fallback_msg || ''),
      shortTermMemory: rawConfig.short_term_memory_enabled !== false,
      longTermMemory: rawConfig.long_term_memory_enabled !== false,
      longTermEveryTurns: Number(rawConfig.long_term_memory_every_turns ?? 5),
      feedbackEnabled: rawConfig.feedback_enabled !== false,
      suggestionEnabled: rawConfig.suggestion_enabled !== false,
      handoffEnabled: rawConfig.handoff_enabled === true,
      handoffWaitTime: Number(rawConfig.handoff_wait_time ?? 60),
      handoffKeywords: Array.isArray(rawConfig.handoff_keywords)
        ? (rawConfig.handoff_keywords as string[]).join(',') : '',
      handoffSceneIds: Array.isArray(rawConfig.handoff_scene_ids)
        ? rawConfig.handoff_scene_ids as string[] : [],
      handoffLowConfidence: rawConfig.handoff_low_confidence_enabled !== false,
      handoffThreshold: Number(rawConfig.handoff_confidence_threshold ?? 0.6),
      maxQueueSeconds: Number(rawConfig.max_queue_seconds ?? 300),
      handoffQueueMessage: String(rawConfig.handoff_queue_message || ''),
      handoffTimeoutMessage: String(rawConfig.handoff_timeout_message || ''),
      workStart: String((rawConfig.working_hours as any)?.start || '09:00'),
      workEnd: String((rawConfig.working_hours as any)?.end || '18:00'),
      workTimezone: String((rawConfig.working_hours as any)?.timezone || 'Asia/Shanghai'),
      outsidePolicy: String((rawConfig.working_hours as any)?.outside_policy || 'bot_continues'),
      sensitiveWords: Array.isArray(rawConfig.sensitive_words)
        ? (rawConfig.sensitive_words as string[]).join(',')
        : '',
      sensitiveWordCollections: Array.isArray(rawConfig.sensitive_word_collection_ids)
        ? rawConfig.sensitive_word_collection_ids as string[] : [],
      sensitiveInputPolicy: String(rawConfig.sensitive_input_policy || 'pass'),
      sensitiveOutputPolicy: String(rawConfig.sensitive_output_policy || 'pass'),
    };

    const preferred = loadedIntents.findIndex((i) => !i.isFallback);
    activeStep3Intent.value = preferred >= 0 ? preferred : 0;
  } catch (error) {
    showToast(error instanceof Error ? error.message : '加载失败', 'error');
  } finally {
    if (showLoading) loading.value = false;
  }
}

function buildConfig(): Record<string, unknown> {
  return {
    ...extraConfig.value,
    intent_recognition_mode: form.value.intentMode,
    intent_instructions: form.value.intentInstructions,
    aggregation_mode: form.value.aggregationMode,
    rag_preset: form.value.ragPreset,
    model_rotation: form.value.contextStrategy === 'none' ? 'none' : 'char_based',
    model_strategy: form.value.contextStrategy === 'none' ? 'fixed' : 'char_based',
    primary_model: form.value.primaryModel,
    backup_model: form.value.backupModel,
    context_strategy: form.value.contextStrategy,
    char_threshold: form.value.contextStrategy === '230k' ? 230000
      : form.value.contextStrategy === '1m' ? 1000000 : 0,
    char_upgrade_model: form.value.contextStrategy === 'none'
      ? '' : form.value.charUpgradeModel,
    failure_policy: {
      ...(extraConfig.value.failure_policy as Record<string, unknown> || {}),
      rag: {
        action: form.value.ragFailureAction,
        retries: form.value.ragRetries,
        fallback_msg: form.value.ragFallbackMsg,
      },
      tool: {
        action: form.value.toolFailureAction,
        retries: form.value.toolRetries,
        fallback_msg: form.value.toolFallbackMsg,
      },
    },
    short_term_memory_enabled: form.value.shortTermMemory,
    long_term_memory_enabled: form.value.longTermMemory,
    long_term_memory_every_turns: form.value.longTermEveryTurns,
    feedback_enabled: form.value.feedbackEnabled,
    suggestion_enabled: form.value.suggestionEnabled,
    handoff_enabled: form.value.handoffEnabled,
    handoff_wait_time: form.value.handoffWaitTime,
    handoff_keywords: form.value.handoffKeywords.split(',').map((v) => v.trim()).filter(Boolean),
    handoff_scene_ids: form.value.handoffSceneIds,
    handoff_low_confidence_enabled: form.value.handoffLowConfidence,
    handoff_confidence_threshold: form.value.handoffThreshold,
    max_queue_seconds: form.value.maxQueueSeconds,
    handoff_queue_message: form.value.handoffQueueMessage,
    handoff_timeout_message: form.value.handoffTimeoutMessage,
    working_hours: {
      start: form.value.workStart,
      end: form.value.workEnd,
      timezone: form.value.workTimezone,
      outside_policy: form.value.outsidePolicy,
    },
    sensitive_words: form.value.sensitiveWords
      .split(',').map((w) => w.trim()).filter(Boolean),
    sensitive_word_collection_ids: form.value.sensitiveWordCollections,
    sensitive_input_policy: form.value.sensitiveInputPolicy,
    sensitive_output_policy: form.value.sensitiveOutputPolicy,
  };
}

function toggleCollection(id: string): void {
  const list = form.value.sensitiveWordCollections;
  const idx = list.indexOf(id);
  if (idx >= 0) list.splice(idx, 1);
  else list.push(id);
}

function stepError(step: number): string | null {
  if (step === 1 && !form.value.name.trim()) return '请输入机器人名称';
  if (step === 2) {
    if (intents.value.length < 1) return '至少设置一种意图';
    for (const [i, intent] of intents.value.entries()) {
      if (!intent.name.trim()) return `请填写第 ${i + 1} 个意图的分类名称`;
      if (!intent.description.trim()) return `请填写第 ${i + 1} 个意图的描述`;
    }
    const names = intents.value.map((i) => i.name.trim());
    if (new Set(names).size !== names.length) return '意图名称不能重复';
    const fallbackCount = intents.value.filter((i) => i.isFallback).length;
    if (fallbackCount !== 1) return '请设置且只设置一个兜底场景';
  }
  if (step === 3) {
    for (const [i, intent] of intents.value.entries()) {
      if ((intent.taskType === 'rag' || intent.taskType === 'agent_rag') && !intent.kbId) {
        return `请为第 ${i + 1} 个意图选择知识库`;
      }
    }
  }
  return null;
}

function jumpToStep(target: number): void {
  if (target <= editStep.value) {
    editStep.value = target;
    return;
  }
  for (let step = editStep.value; step < target; step += 1) {
    const error = stepError(step);
    if (error) {
      showToast(`请先完成第 ${step} 步：${error}`, 'error');
      return;
    }
  }
  editStep.value = target;
}

function nextStep(): void {
  const error = stepError(editStep.value);
  if (error) {
    showToast(error, 'error');
    return;
  }
  if (editStep.value < 4) editStep.value += 1;
}

function prevStep(): void {
  if (editStep.value > 1) editStep.value -= 1;
}

function openEditIntent(index: number): void {
  editingIntentIndex.value = index;
  editingIntentDraft.value = {
    ...intents.value[index],
    toolIds: [...intents.value[index].toolIds],
    bindings: [...intents.value[index].bindings],
  };
}

function saveEditIntent(): void {
  if (editingIntentDraft.value && editingIntentIndex.value !== null) {
    const index = editingIntentIndex.value;
    if (editingIntentDraft.value.isFallback) setFallback(index);
    intents.value[index] = {
      ...editingIntentDraft.value,
      toolIds: [...editingIntentDraft.value.toolIds],
      bindings: [...editingIntentDraft.value.bindings],
    };
  }
  editingIntentIndex.value = null;
  editingIntentDraft.value = null;
}

function cancelEditIntent(): void {
  editingIntentIndex.value = null;
  editingIntentDraft.value = null;
}

function addIntent(): void {
  if (intents.value.length >= MAX_INTENTS) {
    showToast(`最多只能设置 ${MAX_INTENTS} 种意图`, 'error');
    return;
  }
  intents.value.push(newIntent());
}

async function removeIntent(index: number): Promise<void> {
  const intent = intents.value[index];
  if (intent.id && !await askConfirm(`确认删除意图「${intent.name}」？点击底部保存后生效。`, '删除意图')) {
    return;
  }
  if (intent.id) removedSceneIds.value.push(intent.id);
  intents.value.splice(index, 1);
  if (activeStep3Intent.value >= intents.value.length) {
    activeStep3Intent.value = Math.max(0, intents.value.length - 1);
  }
}

function setFallback(index: number): void {
  intents.value.forEach((intent, i) => {
    intent.isFallback = i === index;
  });
}

function onToolToggle(index: number, toolId: string, event: Event): void {
  const checked = (event.target as HTMLInputElement).checked;
  const intent = intents.value[index];
  const ids = intent.toolIds;
  const position = ids.indexOf(toolId);
  if (checked && position < 0) {
    ids.push(toolId);
    if (!intent.bindings.some((binding) => binding.tool_id === toolId)) {
      intent.bindings.push({
        id: '', tool_id: toolId, enabled: true,
        failure_policy: { action: '', retries: 0, fallback_msg: '', idempotent: false },
      });
    }
  }
  if (!checked && position >= 0) {
    ids.splice(position, 1);
    intent.bindings = intent.bindings.filter((binding) => binding.id || binding.tool_id !== toolId);
  }
}

function bindingFor(intent: EditorIntent, toolId: string): SceneToolBinding | undefined {
  return intent.bindings.find((binding) => binding.tool_id === toolId);
}

function policyFor(intent: EditorIntent, toolId: string): Partial<ToolFailurePolicy> {
  const binding = bindingFor(intent, toolId);
  if (!binding) return {};
  binding.failure_policy ||= {};
  return binding.failure_policy;
}

function modelName(id: string): string {
  return models.value.find((m) => m.id === id)?.name || '未设置';
}

function modelSummary(): string {
  const primary = form.value.primaryModel ? modelName(form.value.primaryModel) : '默认模型';
  const parts = [`主模型：${primary}`];
  const strategyLabel = { none: '不启用', '230k': '超 230K', '1m': '超 1M' }[form.value.contextStrategy];
  parts.push(`上下文策略：${strategyLabel}`);
  if (form.value.contextStrategy !== 'none') {
    parts.push(`升级：${modelName(form.value.charUpgradeModel)}`);
  }
  parts.push(form.value.backupModel ? `备用：${modelName(form.value.backupModel)}` : '备用：未设置');
  return parts.join(' · ');
}

function failureActionLabel(action: string, retries: number): string {
  const base: Record<string, string> = {
    none: '直接告知用户',
    retry: `自动重试 ${retries} 次，仍失败则告知用户`,
    degrade_to_no_rag: '跳过检索，由模型直接回答',
    continue_without_result: '跳过该步骤，继续执行',
    fallback_message: '使用自定义提示语',
  };
  return base[action] || action;
}

function toolMethod(intent: EditorIntent, toolId: string): string {
  const bound = bindingFor(intent, toolId)?.method;
  if (bound) return bound;
  return tools.value.find((tool) => tool.id === toolId)?.method || 'GET';
}

async function saveAll(): Promise<void> {
  for (let step = 1; step <= 3; step += 1) {
    const error = stepError(step);
    if (error) {
      editStep.value = step;
      showToast(error, 'error');
      return;
    }
  }

  saving.value = true;
  try {
    const result = await api<{ config_version: number }>(`/api/chatbots/${botId.value}`, {
      method: 'PUT',
      body: {
        name: form.value.name.trim(),
        description: form.value.description,
        config: buildConfig(),
      },
    });

    for (const sceneId of removedSceneIds.value) {
      await api(`/api/scenes/${sceneId}`, { method: 'DELETE' });
    }
    removedSceneIds.value = [];

    for (const intent of intents.value) {
      const body = {
        name: intent.name.trim(),
        description: intent.description.trim(),
        system_prompt: intent.systemPrompt,
        task_type: intent.taskType,
        llm_model_id: intent.llmModelId || null,
        kb_id: (intent.taskType === 'rag' || intent.taskType === 'agent_rag') ? (intent.kbId || null) : null,
        is_fallback: intent.isFallback,
      };

      let sceneId = intent.id;
      if (!sceneId) {
        const created = await api<{ id: string }>(`/api/chatbots/${botId.value}/scenes`, {
          method: 'POST',
          body,
        });
        sceneId = created.id;
        intent.id = created.id;
      } else {
        await api(`/api/scenes/${sceneId}`, { method: 'PUT', body });
      }

      const removedBindings = intent.bindings.filter(
        (binding) => !intent.toolIds.includes(binding.tool_id)
      );
      for (const binding of removedBindings) {
        await api(`/api/scene-tools/${binding.id}`, { method: 'DELETE' });
      }
      intent.bindings = intent.bindings.filter(
        (binding) => intent.toolIds.includes(binding.tool_id)
      );

      for (const toolId of intent.toolIds) {
        const existing = intent.bindings.find((binding) => binding.tool_id === toolId && binding.id);
        const policy = existing?.failure_policy || {};
        const body = {
          enabled: true,
          failure_policy: {
            ...policy,
            action: policy.action || 'inherit',
            retries: Number(policy.retries ?? 0),
            fallback_msg: policy.fallback_msg || '',
          },
          idempotent: policy.idempotent === true,
        };
        if (existing) {
          await api(`/api/scene-tools/${existing.id}`, { method: 'PUT', body });
        } else {
          const created = await api<{ id: string }>(`/api/scenes/${sceneId}/tools`, {
            method: 'POST',
            body: { tool_id: toolId, ...body },
          });
          const local = intent.bindings.find((binding) => binding.tool_id === toolId);
          if (local) local.id = created.id;
          else intent.bindings.push({ id: created.id, tool_id: toolId, enabled: true });
        }
      }
    }

    if (bot.value) bot.value.config_version = result.config_version;
    showToast('所有修改已保存', 'success');
    await load(false);
  } catch (error) {
    showToast(error instanceof Error ? error.message : '保存失败', 'error');
  } finally {
    saving.value = false;
  }
}

async function loadVersions(): Promise<void> {
  versionLoading.value = true;
  try {
    versions.value = await api<BotVersion[]>(`/api/chatbots/${botId.value}/versions`);
    if (!compareA.value && versions.value.length) compareA.value = versions.value[0].id;
    if (!compareB.value && versions.value.length > 1) compareB.value = versions.value[1].id;
  } catch (error) {
    showToast(error instanceof Error ? error.message : '版本加载失败', 'error');
  } finally {
    versionLoading.value = false;
  }
}

function openVersionManager(): void {
  showVersionManager.value = true;
  compareResult.value = null;
  void loadVersions();
}

async function archiveCurrent(): Promise<void> {
  archiving.value = true;
  try {
    const result = await api<{ duplicate: boolean; duplicate_no: number | null; version_no: number }>(
      `/api/chatbots/${botId.value}/versions/archive`,
      { method: 'POST', body: { change_note: archiveNote.value.trim() } },
    );
    if (result.duplicate) {
      showToast(`与 v${result.duplicate_no} 内容完全相同，无需重复归档`, 'error');
    } else {
      showToast(`已归档为 v${result.version_no}`, 'success');
      archiveNote.value = '';
      showArchive.value = false;
    }
    await loadVersions();
    const botData = await api<Bot>(`/api/chatbots/${botId.value}`);
    if (bot.value) bot.value.config_version = botData.config_version;
  } catch (error) {
    showToast(error instanceof Error ? error.message : '归档失败', 'error');
  } finally {
    archiving.value = false;
  }
}

async function rollbackTo(version: BotVersion): Promise<void> {
  if (!await askConfirm(`确认回滚到 v${version.version_no}？将发布该版本并同步当前配置。`, '版本回滚')) return;
  try {
    await api(`/api/chatbots/${botId.value}/rollback`, {
      method: 'POST', body: { version_id: version.id },
    });
    showToast('回滚成功', 'success');
    await loadVersions();
    await load(false);
  } catch (error) {
    showToast(error instanceof Error ? error.message : '回滚失败', 'error');
  }
}

function openVersionEdit(version: BotVersion): void {
  editingVersion.value = version;
  editNote.value = version.change_note || '';
  editConfig.value = JSON.stringify(version.config || {}, null, 2);
  editScenes.value = JSON.stringify(version.scenes || [], null, 2);
}

async function saveVersionEdit(): Promise<void> {
  if (!editingVersion.value) return;
  let config: Record<string, unknown>;
  let scenes: Array<Record<string, unknown>>;
  try {
    config = JSON.parse(editConfig.value || '{}');
    scenes = JSON.parse(editScenes.value || '[]');
  } catch {
    showToast('配置或意图 JSON 格式错误', 'error');
    return;
  }
  if (typeof config !== 'object' || Array.isArray(config) || !Array.isArray(scenes)) {
    showToast('配置须为 JSON 对象、意图须为 JSON 数组', 'error');
    return;
  }
  savingVersion.value = true;
  try {
    await api(`/api/chatbots/${botId.value}/versions/${editingVersion.value.id}`, {
      method: 'PUT',
      body: { change_note: editNote.value.trim(), config, scenes },
    });
    showToast('版本已更新', 'success');
    editingVersion.value = null;
    await loadVersions();
  } catch (error) {
    showToast(error instanceof Error ? error.message : '保存失败', 'error');
  } finally {
    savingVersion.value = false;
  }
}

async function removeVersion(version: BotVersion): Promise<void> {
  if (!await askConfirm(`确认删除 v${version.version_no}？已发布或被 AB 实验引用的版本不可删除。`, '删除版本')) return;
  try {
    await api(`/api/chatbots/${botId.value}/versions/${version.id}`, { method: 'DELETE' });
    showToast('已删除', 'success');
    await loadVersions();
  } catch (error) {
    showToast(error instanceof Error ? error.message : '删除失败', 'error');
  }
}

async function compareSelected(): Promise<void> {
  if (!compareA.value || !compareB.value || compareA.value === compareB.value) {
    showToast('请选择两个不同的版本', 'error');
    return;
  }
  comparing.value = true;
  try {
    compareResult.value = await api<Record<string, unknown>>(
      `/api/chatbots/${botId.value}/versions/compare?a=${compareA.value}&b=${compareB.value}`,
    );
  } catch (error) {
    showToast(error instanceof Error ? error.message : '对比失败', 'error');
  } finally {
    comparing.value = false;
  }
}

async function sendTrial(): Promise<void> {
  const message = trialInput.value.trim();
  if (!message) return;
  trialInput.value = '';
  trialMessages.value.push({ role: 'user', content: message });
  trialLoading.value = true;
  try {
    const draftScenes = intents.value.map((intent) => ({
      id: intent.id || intent.key,
      name: intent.name,
      description: intent.description,
      system_prompt: intent.systemPrompt,
      task_type: intent.taskType,
      llm_model_id: intent.llmModelId || null,
      kb_id: intent.kbId || null,
      is_fallback: intent.isFallback,
    }));
    const result = await api<Record<string, unknown>>(`/api/trial/${botId.value}`, {
      method: 'POST',
      body: {
        message,
        draft_config: buildConfig(),
        draft_scenes: draftScenes,
      },
    });
    trialMessages.value.push({
      role: 'assistant',
      content: String(result.response || '无响应'),
      debug: result,
    });
    trialDebug.value = JSON.stringify({
      matched_scenes: result.matched_scenes,
      scores: result.scores,
      selected_model: result.selected_model,
      rag_sources: result.rag_sources,
      tool_calls: result.tool_calls,
      events: result.events,
    }, null, 2);
  } catch (error) {
    trialMessages.value.push({
      role: 'assistant',
      content: `出错了：${error instanceof Error ? error.message : '未知错误'}`,
    });
  } finally {
    trialLoading.value = false;
  }
}

onMounted(() => { void load(); });
</script>

<template>
  <div>
    <template v-if="loading">
      <div class="card">加载中...</div>
    </template>
    <template v-else-if="bot">
      <div class="page-header between">
        <div class="row">
          <button class="btn btn-outline btn-sm" @click="router.push('/apps')">← 返回列表</button>
          <div>
            <h1 style="display:inline;margin-left:8px">{{ form.name || bot.name }}</h1>
            <p>{{ stepHint }} · 配置版本 v{{ bot.config_version }}</p>
          </div>
        </div>
        <div class="row">
          <button class="btn btn-outline" @click="openVersionManager">版本管理</button>
          <button class="btn btn-outline" @click="trialExpanded = !trialExpanded">
            {{ trialExpanded ? '收起试运行' : '试运行' }}
          </button>
          <button class="btn btn-primary" @click="router.push(`/apps/${botId}/publish`)">去发布</button>
        </div>
      </div>

      <div class="editor-workspace">
        <div class="card editor-main">
          <div class="wizard-steps mb-24">
            <div
              v-for="(step, index) in wizardSteps"
              :key="step"
              class="wizard-step"
              :class="{ active: editStep === index + 1, done: editStep > index + 1 }"
              @click="jumpToStep(index + 1)"
            >{{ index + 1 }}. {{ step }}</div>
          </div>

          <!-- 第一步：基本信息 -->
          <template v-if="editStep === 1">
            <div class="form-item">
              <label class="form-label">机器人名称</label>
              <input v-model="form.name" class="input" placeholder="例如：售后客服助手" />
            </div>
            <div class="form-item">
              <label class="form-label">用途描述</label>
              <textarea v-model="form.description" class="textarea" placeholder="简单描述这个 ChatBot 的用途"></textarea>
            </div>
            <div class="form-item">
              <label class="form-label">意图识别模式</label>
              <label class="switch">
                <input v-model="form.intentMode" type="radio" name="editorIntentMode" value="single" />
                单选互斥 —— 只识别一种意图
              </label>
              <label class="switch">
                <input v-model="form.intentMode" type="radio" name="editorIntentMode" value="multi" />
                多选多命中 —— 可同时识别多种意图
              </label>
            </div>
            <div v-if="form.intentMode === 'multi'" class="form-item">
              <label class="form-label">多命中聚合方式</label>
              <select v-model="form.aggregationMode" class="select">
                <option v-if="form.aggregationMode === 'primary_with_supplement'" value="primary_with_supplement">主意图 + 补充（当前配置）</option>
                <option value="concatenate">直接拼接</option>
                <option value="summarize">模型汇总</option>
              </select>
              <div class="form-hint">多选多命中模式下，多个意图分支的回答如何合并。</div>
            </div>
          </template>

          <!-- 第二步：意图列表 -->
          <template v-else-if="editStep === 2">
            <div class="form-item">
              <label class="form-label">分类指令（可选）</label>
              <textarea v-model="form.intentInstructions" class="textarea" style="min-height:60px" placeholder="补充分类规则，例如：边界模糊时优先归到第一个意图"></textarea>
            </div>

            <div class="between mb-16 mt-16">
              <div class="small muted">已设置 {{ intents.length }} / {{ MAX_INTENTS }} 种意图</div>
              <button class="btn btn-outline btn-sm" :disabled="intents.length >= MAX_INTENTS" @click="addIntent">+ 添加意图</button>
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
                <tr v-for="(intent, index) in intents" :key="intent.key">
                  <td style="color:#9ca3af">{{ index + 1 }}</td>
                  <td style="font-weight:600">{{ intent.name || '未命名' }}</td>
                  <td class="small muted" style="max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{{ intent.description || '—' }}</td>
                  <td>
                    <input
                      type="radio"
                      :name="`editor-fallback-${editStep}`"
                      :checked="intent.isFallback"
                      @change="setFallback(index)"
                    />
                  </td>
                  <td>
                    <button class="btn btn-ghost btn-sm" @click="openEditIntent(index)">编辑</button>
                    <button class="btn btn-ghost btn-sm" :disabled="intents.length <= 1" @click="removeIntent(index)">删除</button>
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
                <textarea v-model="editingIntentDraft.description" class="textarea" style="min-height:80px" placeholder="例如：用户咨询订单状态、物流进度或下单结果"></textarea>
                <div class="form-hint">大模型根据这段描述做语义分类，描述越清晰越稳定。</div>
              </div>
            </BaseModal>
          </template>

          <!-- 第三步：任务逻辑 -->
          <template v-else-if="editStep === 3">
            <div style="display:flex;gap:24px">
              <div style="width:200px;flex-shrink:0">
                <div class="small muted mb-8">选择意图编辑</div>
                <div
                  v-for="(intent, index) in intents"
                  :key="intent.key"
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

              <div style="flex:1;min-width:0">
                <div v-if="intents[activeStep3Intent]" class="card" style="box-shadow:none">
                  <div class="between mb-12">
                    <b style="font-size:15px">
                      意图 {{ activeStep3Intent + 1 }}：{{ intents[activeStep3Intent].name || '未命名' }}
                    </b>
                  </div>

                  <div class="form-item">
                    <label class="form-label">任务逻辑</label>
                    <div class="task-type-grid">
                      <label class="task-type-card" :class="{ active: intents[activeStep3Intent].taskType === 'chat' }">
                        <input v-model="intents[activeStep3Intent].taskType" type="radio" :name="`editor-task-${activeStep3Intent}`" value="chat" />
                        <b>直接大模型对话</b>
                        <span class="small muted">按系统提示词直接生成回答</span>
                      </label>
                      <label class="task-type-card" :class="{ active: intents[activeStep3Intent].taskType === 'rag' }">
                        <input v-model="intents[activeStep3Intent].taskType" type="radio" :name="`editor-task-${activeStep3Intent}`" value="rag" />
                        <b>RAG 知识库检索</b>
                        <span class="small muted">先从知识库召回，再生成回答</span>
                      </label>
                      <label class="task-type-card" :class="{ active: intents[activeStep3Intent].taskType === 'agent_rag' }">
                        <input v-model="intents[activeStep3Intent].taskType" type="radio" :name="`editor-task-${activeStep3Intent}`" value="agent_rag" />
                        <b>Agent-RAG 多轮召回</b>
                        <span class="small muted">检索后不足自动改写问题再检索，成本更高</span>
                      </label>
                    </div>
                  </div>

                  <div v-if="intents[activeStep3Intent].taskType === 'rag' || intents[activeStep3Intent].taskType === 'agent_rag'" class="form-item">
                    <label class="form-label">绑定知识库</label>
                    <select v-model="intents[activeStep3Intent].kbId" class="select">
                      <option value="">请选择知识库</option>
                      <option v-for="kb in knowledgeBases" :key="kb.id" :value="kb.id">{{ kb.name }}</option>
                    </select>
                  </div>

                  <div class="form-item">
                    <label class="form-label">系统提示词</label>
                    <textarea v-model="intents[activeStep3Intent].systemPrompt" class="textarea" style="min-height:120px" placeholder="这一意图分支生成回答时使用的提示词"></textarea>
                  </div>

                  <div class="form-item">
                    <label class="form-label">绑定模型（可选）</label>
                    <select v-model="intents[activeStep3Intent].llmModelId" class="select">
                      <option value="">不选即沿用默认模型</option>
                      <option v-for="model in models" :key="model.id" :value="model.id">{{ model.name }}</option>
                    </select>
                  </div>

                  <div class="form-item">
                    <label class="form-label">绑定工具（可选）</label>
                    <div v-if="tools.length === 0" class="small muted">暂无可绑定的工具，请先到「工具与 MCP」页面注册。</div>
                    <div v-else style="display:flex;flex-direction:column;gap:4px">
                      <label v-for="tool in tools" :key="tool.id" class="switch" style="margin-bottom:2px">
                        <input
                          type="checkbox"
                          :checked="intents[activeStep3Intent].toolIds.includes(tool.id)"
                          @change="onToolToggle(activeStep3Intent, tool.id, $event)"
                        />
                        {{ tool.name }} <span class="small muted">（{{ tool.tool_type }}{{ tool.description ? ' · ' + tool.description : '' }}）</span>
                      </label>
                    </div>
                    <div v-for="toolId in intents[activeStep3Intent].toolIds" :key="`policy-${toolId}`" class="card mt-8" style="padding:10px;background:#f9fafb">
                      <div class="small" style="font-weight:600">{{ tools.find((t) => t.id === toolId)?.name || toolId }} · 失败策略覆盖</div>
                      <div class="grid-2 mt-8">
                        <select v-model="policyFor(intents[activeStep3Intent], toolId).action" class="select">
                          <option value="">跟随 Bot 默认</option>
                          <option value="none">无 — 失败即停</option>
                          <option value="retry">重试后停止</option>
                          <option value="continue_without_result">跳过工具继续</option>
                          <option value="fallback_message">返回兜底文案</option>
                        </select>
                        <input v-model.number="policyFor(intents[activeStep3Intent], toolId).retries" class="input" type="number" min="0" title="额外重试次数" placeholder="额外重试次数" />
                        <input v-model="policyFor(intents[activeStep3Intent], toolId).fallback_msg" class="input" placeholder="覆盖兜底文案（可选）" />
                        <label class="switch small">
                          <input v-model="policyFor(intents[activeStep3Intent], toolId).idempotent" type="checkbox" />
                          幂等，允许安全重试
                        </label>
                      </div>
                      <div class="form-hint">{{ toolMethod(intents[activeStep3Intent], toolId) }} 方法默认仅 GET/HEAD/OPTIONS 可重试；POST 等非幂等方法必须显式勾选。</div>
                    </div>
                    <div class="form-hint">选择后，此意图分支会调用这些工具；策略修改在底部保存后生效。</div>
                  </div>
                </div>
              </div>
            </div>
          </template>

          <!-- 第四步：其他设置 -->
          <template v-else>
            <details class="runtime-group" :open="false">
              <summary class="runtime-group-title">
                <span><b>AI 模型选择</b> — 用哪个模型、主模型不可用时怎么办</span>
                <span class="runtime-group-summary">{{ modelSummary() }}</span>
              </summary>
              <div class="grid-2 mt-16">
                <div class="form-item">
                  <label class="form-label">主模型</label>
                  <select v-model="form.primaryModel" class="select">
                    <option value="">默认（自动使用第一个可用模型）</option>
                    <option v-for="model in models" :key="model.id" :value="model.id">{{ model.name }}</option>
                  </select>
                  <div class="form-hint">普通对话默认使用的主模型。某个意图单独指定了模型时，以该意图的设置为准。</div>
                </div>
                <div class="form-item">
                  <label class="form-label">备用模型</label>
                  <select v-model="form.backupModel" class="select">
                    <option value="">不设置</option>
                    <option v-for="model in models" :key="model.id" :value="model.id">{{ model.name }}</option>
                  </select>
                  <div class="form-hint">主模型调用失败（如欠费、网关故障）时，自动换用该模型重试一次。</div>
                </div>
                <div class="form-item">
                  <label class="form-label">上下文长度策略</label>
                  <select v-model="form.contextStrategy" class="select">
                    <option value="none">不启用</option>
                    <option value="230k">上下文超 230K</option>
                    <option value="1m">上下文超 1M</option>
                  </select>
                  <div class="form-hint">用户消息超过所选长度时，改用下方指定的模型处理；短消息仍用主模型，以节省成本。默认不启用。</div>
                </div>
                <div class="form-item" v-if="form.contextStrategy !== 'none'">
                  <label class="form-label">升级模型</label>
                  <select v-model="form.charUpgradeModel" class="select">
                    <option value="">未设置（不生效）</option>
                    <option v-for="model in models" :key="model.id" :value="model.id">{{ model.name }}</option>
                  </select>
                </div>
              </div>
            </details>

            <details class="runtime-group" :open="false">
              <summary class="runtime-group-title">
                <span><b>AI 出错时怎么处理</b> — 查不到资料 / 调用不了外部系统</span>
                <span class="runtime-group-summary">知识库：{{ failureActionLabel(form.ragFailureAction, form.ragRetries) }} · 工具：{{ failureActionLabel(form.toolFailureAction, form.toolRetries) }}</span>
              </summary>
              <div class="mt-8 form-hint">配置知识库检索失败或工具调用失败时的处理策略，默认直接告知用户，不会编造回答。</div>

              <div class="policy-block mt-16">
                <div class="policy-block-title">知识库查不到资料时</div>
                <select v-model="form.ragFailureAction" class="select">
                  <option value="none">直接告知用户暂时查不到</option>
                  <option value="retry">自动重试，仍失败则告知用户</option>
                  <option value="degrade_to_no_rag">重试后仍失败则跳过检索，由模型直接回答</option>
                  <option value="fallback_message">重试后仍失败则使用自定义提示语</option>
                </select>
                <div class="form-item mt-16" v-if="form.ragFailureAction !== 'none'">
                  <label class="form-label">检索失败后重试次数</label>
                  <input v-model.number="form.ragRetries" class="input" type="number" min="0" />
                  <div class="form-hint">0 = 只尝试一次；数字越大越稳定，但响应越慢。</div>
                </div>
                <div class="form-item mt-16" v-if="form.ragFailureAction === 'fallback_message'">
                  <label class="form-label">自定义"查不到"时的提示语（可选）</label>
                  <input v-model="form.ragFallbackMsg" class="input" placeholder="留空则使用默认提示" />
                </div>
              </div>

              <div class="policy-block mt-16">
                <div class="policy-block-title">调用外部系统（查订单等）失败时</div>
                <select v-model="form.toolFailureAction" class="select">
                  <option value="none">直接告知用户暂时无法调用</option>
                  <option value="retry">自动重试，仍失败则告知用户</option>
                  <option value="continue_without_result">重试后仍失败则跳过该步骤，继续执行</option>
                  <option value="fallback_message">重试后仍失败则使用自定义提示语</option>
                </select>
                <div class="form-item mt-16" v-if="form.toolFailureAction !== 'none'">
                  <label class="form-label">工具调用失败后重试次数</label>
                  <input v-model.number="form.toolRetries" class="input" type="number" min="0" />
                </div>
                <div class="form-item mt-16" v-if="form.toolFailureAction === 'fallback_message'">
                  <label class="form-label">自定义"调用失败"时的提示语（可选）</label>
                  <input v-model="form.toolFallbackMsg" class="input" placeholder="留空则使用默认提示；可在单个意图中单独配置，优先级更高" />
                </div>
              </div>
            </details>

            <details class="runtime-group" :open="false">
              <summary class="runtime-group-title">
                <span><b>敏感词</b> — 用户发 / 机器人回答里出现敏感词怎么办</span>
                <span class="runtime-group-summary">
                  {{
                    form.sensitiveWordCollections.length > 0
                      ? `已引用 ${form.sensitiveWordCollections.length} 个集合`
                        + (form.sensitiveWords.trim() ? ` + ${form.sensitiveWords.split(',').filter(Boolean).length} 个自定义词` : '')
                      : (form.sensitiveWords ? `已设置 ${form.sensitiveWords.split(',').filter(Boolean).length} 个敏感词` : '未设置敏感词')
                  }}
                </span>
              </summary>
              <div class="form-item mt-16">
                <label class="form-label">引用敏感词集合（工作空间全局维护）</label>
                <div v-if="collections.length === 0" class="small muted">暂无集合，可到「工作空间 → 敏感词集合」创建；引用后自动生效，集合更新即时同步。</div>
                <div v-else class="collection-checks">
                  <label v-for="c in collections" :key="String(c.id)" class="switch">
                    <input
                      type="checkbox"
                      :value="String(c.id)"
                      :checked="form.sensitiveWordCollections.includes(String(c.id))"
                      @change="toggleCollection(String(c.id))"
                    />
                    {{ c.name }}（{{ c.word_count }} 个词）
                  </label>
                </div>
              </div>
              <div class="form-item mt-16">
                <label class="form-label">补充敏感词列表（用逗号隔开，可选）</label>
                <input v-model="form.sensitiveWords" class="input" placeholder="例如：退款、投诉、投诉客服" />
                <div class="form-hint">与引用的集合叠加生效；不填写则仅使用集合词库。</div>
              </div>
              <div class="grid-2 mt-16">
                <div class="form-item">
                  <label class="form-label">用户发来的话里有敏感词时</label>
                  <select v-model="form.sensitiveInputPolicy" class="select">
                    <option value="pass">不管，正常处理</option>
                    <option value="mask">把敏感词换成 * 再让 AI 看</option>
                    <option value="block">直接拦下来，不送 AI</option>
                  </select>
                </div>
                <div class="form-item">
                  <label class="form-label">AI 准备回答的话里有敏感词时</label>
                  <select v-model="form.sensitiveOutputPolicy" class="select">
                    <option value="pass">不管，直接发给用户</option>
                    <option value="mask">把敏感词换成 * 再发给用户</option>
                    <option value="block">拦下来，不给用户发</option>
                  </select>
                </div>
              </div>
            </details>

            <details class="runtime-group" :open="false">
              <summary class="runtime-group-title">
                <span><b>怎么查资料 & 记对话</b> — 检索力度 / 会话记忆 / 长期记忆</span>
                <span class="runtime-group-summary">查资料：{{ { standard: '均衡', deep: '深挖+排序', fast: '快速粗查' }[form.ragPreset] }} · 记对话：{{ form.shortTermMemory ? '开' : '关' }} · 记偏好：{{ form.longTermMemory ? '开' : '关' }}</span>
              </summary>
              <div class="form-item mt-16">
                <label class="form-label">知识库检索力度</label>
                <select v-model="form.ragPreset" class="select">
                  <option value="standard">均衡（推荐）— 速度与准确度平衡</option>
                  <option value="deep">深挖与重排 — 更准确，但更慢、成本更高</option>
                  <option value="fast">快速检索 — 速度快，可能遗漏部分内容</option>
                </select>
              </div>
              <div class="grid-2 mt-16">
                <div>
                  <label class="switch"><input v-model="form.shortTermMemory" type="checkbox" /> 让模型记得当前对话的内容</label>
                  <div class="form-hint">关闭后模型不会参考上一轮对话，但历史记录仍会保存，不影响查询。</div>
                </div>
                <div>
                  <label class="switch"><input v-model="form.longTermMemory" type="checkbox" /> 记住用户的偏好（长期记忆）</label>
                  <div class="form-hint">例如用户提到的偏好会在跨会话时保留。试用期间不会写入正式记忆。</div>
                </div>
                <div class="form-item">
                  <label class="form-label">每隔几轮记录一次用户偏好</label>
                  <input v-model.number="form.longTermEveryTurns" class="input" type="number" min="1" :disabled="!form.longTermMemory" />
                  <div class="form-hint">数值越小记录越频繁，消耗越多。默认 5。</div>
                </div>
              </div>
            </details>

            <details class="runtime-group" :open="false">
              <summary class="runtime-group-title">
                <span><b>用户反馈 & 推荐问题</b> — 用户反馈与回答后的推荐问题</span>
                <span class="runtime-group-summary">
                  <span :class="form.feedbackEnabled ? 'ok-tag' : 'muted-tag'">{{ form.feedbackEnabled ? '✓ 已启用' : '未启用' }}</span>
                  <span :class="form.suggestionEnabled ? 'ok-tag' : 'muted-tag'">{{ form.suggestionEnabled ? '✓ 已启用' : '未启用' }}</span>
                </span>
              </summary>
              <div class="grid-2 mt-16">
                <div>
                  <label class="switch"><input v-model="form.feedbackEnabled" type="checkbox" /> 允许用户对回答点赞或点踩</label>
                  <div class="form-hint">开启后，真实用户在每条回答底部可进行点赞或点踩，便于评估回答质量。</div>
                </div>
                <div>
                  <label class="switch"><input v-model="form.suggestionEnabled" type="checkbox" /> 回答后推荐 3 个后续问题</label>
                  <div class="form-hint">回答结束后，模型会推荐相关后续问题，用户点击即可继续提问。</div>
                </div>
              </div>
            </details>

            <details class="runtime-group" :open="false">
              <summary class="runtime-group-title">
                <span><b>转人工客服</b> — 什么情况下让用户排队等真人</span>
                <span class="runtime-group-summary">
                  <span :class="form.handoffEnabled ? 'warn-tag' : 'muted-tag'">{{ form.handoffEnabled ? '✓ 已开启' : '默认关闭' }}</span>
                </span>
              </summary>
              <div class="mt-8">
                <label class="switch"><input v-model="form.handoffEnabled" type="checkbox" /> 开启转人工客服</label>
                <div class="form-hint">不开的话，下面所有设置都不会生效。开启后，只要满足任一触发条件（关键词 / 指定意图 / AI 没把握），用户就会进入排队等待真人客服，机器人暂停回复，等真人结束后自动恢复。</div>
              </div>
              <template v-if="form.handoffEnabled">
                <div class="grid-2 mt-16">
                  <div class="form-item">
                    <label class="form-label">用户说哪些话要转人工？</label>
                    <input v-model="form.handoffKeywords" class="input" placeholder="人工、客服、投诉、我要找真人" />
                    <div class="form-hint">用逗号隔开，命中任意一个就触发。</div>
                  </div>
                  <div class="form-item">
                    <label class="form-label">遇到哪些特定意图也要转人工？</label>
                    <select v-model="form.handoffSceneIds" class="select" multiple size="4">
                      <option v-for="(intent, index) in intents" :key="intent.id || intent.key" :value="intent.id || intent.key">
                        {{ intent.name || `意图 ${index + 1}` }}
                      </option>
                    </select>
                    <div class="form-hint">选中的意图一被识别出来，用户就直接排队。按住 Ctrl / Command 多选。</div>
                  </div>
                  <div>
                    <label class="switch"><input v-model="form.handoffLowConfidence" type="checkbox" /> AI 没把握时也转人工</label>
                    <div class="form-hint">AI 觉得自己答不准的时候，直接交给真人。</div>
                    <input v-model.number="form.handoffThreshold" class="input mt-8" type="number" min="0" max="1" step="0.05" :disabled="!form.handoffLowConfidence" />
                    <div class="form-hint">AI 把握度低于这个数就转人工。0.6 = 低于 60% 把握就转，数字越小越容易转给真人。</div>
                  </div>
                  <div class="form-item">
                    <label class="form-label">没人上班的时候，机器人还回答吗？</label>
                    <select v-model="form.outsidePolicy" class="select">
                      <option value="bot_continues">机器人继续回答，不让用户排队（推荐）</option>
                      <option value="queue">仍然让用户排队等</option>
                    </select>
                  </div>
                  <div class="form-item"><label class="form-label">客服上班时间（从）</label><input v-model="form.workStart" class="input" type="time" /></div>
                  <div class="form-item"><label class="form-label">客服上班时间（到）</label><input v-model="form.workEnd" class="input" type="time" /></div>
                  <div class="form-item"><label class="form-label">所在时区</label><input v-model="form.workTimezone" class="input" placeholder="亚洲/上海" /></div>
                  <div class="form-item"><label class="form-label">告诉用户"大概要等多少秒"</label><input v-model.number="form.handoffWaitTime" class="input" type="number" min="0" /></div>
                  <div class="form-item"><label class="form-label">排队超过多少秒就告诉用户"别等了"</label><input v-model.number="form.maxQueueSeconds" class="input" type="number" min="1" /></div>
                  <div class="form-item"><label class="form-label">自定义"正在排队"的提示</label><input v-model="form.handoffQueueMessage" class="input" placeholder="留空用默认提示" /></div>
                  <div class="form-item"><label class="form-label">自定义"排队超时"的提示</label><input v-model="form.handoffTimeoutMessage" class="input" placeholder="留空用默认提示" /></div>
                </div>
              </template>
            </details>

          </template>

          <!-- 底部统一操作栏 -->
          <div class="between mt-24 pt-16" style="border-top:1px solid #e5e7eb">
            <button v-if="editStep > 1" class="btn btn-outline" @click="prevStep">← 上一步</button>
            <div v-else class="small muted">修改尚未保存时，请点击最后一步的「保存修改」</div>
            <div class="row" style="gap:8px">
              <button class="btn btn-ghost" @click="router.push('/apps')">取消</button>
              <button v-if="editStep < 4" class="btn btn-primary" @click="nextStep">下一步 →</button>
              <button v-else class="btn btn-primary" :disabled="saving" @click="saveAll">
                {{ saving ? '保存中...' : '保存修改' }}
              </button>
            </div>
          </div>
        </div>

        <!-- 右侧试运行（折叠时完全隐藏，由顶部按钮触发展开） -->
        <aside v-show="trialExpanded" class="card trial-panel">
          <header class="trial-header" @click="trialExpanded = false">
            <span>试运行</span>
            <span class="small muted">▼ 收起</span>
          </header>
          <div class="trial-body">
            <div class="chat-shell" style="height:420px">
              <div class="chat-header">{{ form.name || bot.name }} · 草稿配置</div>
              <div class="chat-messages">
                <div v-if="trialMessages.length === 0" class="muted small center">发送消息测试当前草稿配置</div>
                <div v-for="(message, index) in trialMessages" :key="index" class="chat-bubble" :class="message.role">
                  {{ message.content }}
                </div>
                <div v-if="trialLoading" class="small muted">思考中...</div>
              </div>
              <div class="chat-input">
                <input v-model="trialInput" placeholder="输入消息..." @keypress.enter="sendTrial" />
                <button class="btn btn-primary" :disabled="trialLoading" @click="sendTrial">发送</button>
              </div>
            </div>
            <div class="card mt-16" style="padding:12px">
              <div class="card-title small">调试信息</div>
              <pre class="small muted" style="white-space:pre-wrap;max-height:160px;overflow:auto;margin:0">{{ trialDebug || '发送一条消息后查看意图、RAG 与工具调用轨迹。' }}</pre>
            </div>
          </div>
        </aside>
      </div>
    </template>

    <!-- === 版本管理弹窗（入口在编辑器顶部） === -->
    <BaseModal
      v-if="showVersionManager"
      title="版本管理"
      wide
      hide-footer
      @close="showVersionManager = false"
    >
      <div class="card mb-16" style="padding: 12px">
        <div class="card-title small">当前配置预览</div>
        <div class="kv-row"><span class="kv-key">机器人名称</span><span>{{ form.name || '未填写' }}</span></div>
        <div class="kv-row"><span class="kv-key">意图数量</span><span>{{ intents.length }} 种</span></div>
        <div class="kv-row"><span class="kv-key">识别模式</span><span>{{ form.intentMode === 'multi' ? '多选多命中' : '单选互斥' }}</span></div>
        <div class="kv-row">
          <span class="kv-key">敏感词</span>
          <span>
            {{
              form.sensitiveWordCollections.length > 0
                ? collections
                    .filter(c => form.sensitiveWordCollections.includes(String(c.id)))
                    .map(c => c.name).join('、')
                    + (form.sensitiveWords ? `（${form.sensitiveWords.split(',').filter(Boolean).length} 个补充词）` : '')
                : (form.sensitiveWords || '无')
            }}
          </span>
        </div>
      </div>
      <div class="between mb-16">
        <p class="muted small" style="margin: 0">保存草稿不会产生版本；仅在此手动归档、发布或回滚时生成版本。</p>
        <button class="btn btn-primary btn-sm" @click="showArchive = true">+ 归档当前配置</button>
      </div>
      <div v-if="versionLoading" class="card">加载中...</div>
      <table v-else class="table">
        <thead><tr><th>版本</th><th>说明</th><th>创建时间</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="v in versions" :key="v.id">
            <td>v{{ v.version_no }}</td>
            <td>{{ v.change_note }}</td>
            <td class="small muted">{{ v.created_at }}</td>
            <td>
              <div class="row" style="gap: 6px">
                <button class="btn btn-ghost btn-sm" @click="rollbackTo(v)">回滚</button>
                <button class="btn btn-ghost btn-sm" @click="openVersionEdit(v)">编辑</button>
                <button class="btn btn-ghost btn-sm" style="color:#b91c1c" @click="removeVersion(v)">删除</button>
              </div>
            </td>
          </tr>
          <tr v-if="!versions.length">
            <td colspan="4" class="small muted">暂无版本，点击「归档当前配置」创建第一个</td>
          </tr>
        </tbody>
      </table>

      <div class="card mt-16" style="padding: 12px">
        <div class="card-title small">版本对比</div>
        <div class="row" style="gap: 8px">
          <select v-model="compareA" class="select">
            <option value="">版本 A</option>
            <option v-for="v in versions" :key="v.id" :value="v.id">v{{ v.version_no }} - {{ v.change_note }}</option>
          </select>
          <select v-model="compareB" class="select">
            <option value="">版本 B</option>
            <option v-for="v in versions" :key="v.id" :value="v.id">v{{ v.version_no }} - {{ v.change_note }}</option>
          </select>
          <button class="btn btn-outline btn-sm" :disabled="comparing" @click="compareSelected">
            {{ comparing ? '对比中...' : '对比' }}
          </button>
        </div>
        <pre
          v-if="compareResult"
          class="small muted mt-16"
          style="white-space: pre-wrap; max-height: 260px; overflow: auto; margin: 0"
        >{{ JSON.stringify(compareResult, null, 2) }}</pre>
      </div>
    </BaseModal>

    <!-- === 归档当前配置 === -->
    <BaseModal
      v-if="showArchive"
      title="归档当前配置为版本"
      confirm-text="归档"
      :loading="archiving"
      @close="showArchive = false"
      @confirm="archiveCurrent"
    >
      <div class="form-item">
        <label class="form-label">版本说明</label>
        <input v-model="archiveNote" class="input" placeholder="例如：上线前归档 / 调整意图提示词" />
        <div class="form-hint">归档的是已保存的草稿配置；若编辑器有未保存修改，请先点「保存修改」。内容完全相同时不会重复创建，会提示相同版本号。</div>
      </div>
    </BaseModal>

    <!-- === 版本二次编辑 === -->
    <BaseModal
      v-if="editingVersion"
      :title="`二次编辑 v${editingVersion.version_no}`"
      wide
      confirm-text="保存"
      :loading="savingVersion"
      @close="editingVersion = null"
      @confirm="saveVersionEdit"
    >
      <div class="form-item">
        <label class="form-label">版本说明</label>
        <input v-model="editNote" class="input" />
      </div>
      <div class="form-item">
        <label class="form-label">配置（JSON）</label>
        <textarea v-model="editConfig" class="textarea" rows="8" spellcheck="false"></textarea>
      </div>
      <div class="form-item">
        <label class="form-label">意图配置（JSON 数组）</label>
        <textarea v-model="editScenes" class="textarea" rows="8" spellcheck="false"></textarea>
      </div>
      <p class="muted small">已发布版本不可编辑；修改仅影响该历史版本，不会改变当前草稿或线上配置。</p>
    </BaseModal>
  </div>
</template>

<style scoped>
.editor-workspace {
  display: flex;
  align-items: flex-start;
  gap: 16px;
}
.editor-main {
  flex: 1;
  min-width: 0;
  padding: 28px 36px;
}
.wizard-side-tab {
  padding: 10px 12px;
  margin-bottom: 4px;
  border-radius: 8px;
  cursor: pointer;
  border: 1px solid transparent;
  transition: background 0.15s, border-color 0.15s;
}
.wizard-side-tab:hover { background: #f3f4f6; }
.wizard-side-tab.active { background: #eff6ff; border-color: #2563eb; }

.trial-panel {
  width: 360px;
  flex-shrink: 0;
  padding: 0;
  overflow: hidden;
  position: sticky;
  top: 16px;
}
.trial-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 16px;
  border-bottom: 1px solid var(--border);
  font-weight: 600;
  cursor: pointer;
  user-select: none;
}
.trial-body { padding: 14px; }

@media (max-width: 1280px) {
  .trial-panel { width: 320px; }
  .editor-main { padding: 24px; }
}

/* 运行时能力折叠面板 */
.runtime-group {
  margin-top: 14px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  padding: 0 14px;
  background: #fafbfc;
}
.runtime-group[open] {
  background: #ffffff;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
}
.runtime-group-title {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 0;
  margin: 0;
  cursor: pointer;
  list-style: none;
  font-size: 13px;
  color: #374151;
  user-select: none;
  text-align: left;
}
.runtime-group-title::-webkit-details-marker { display: none; }
.runtime-group-title::before {
  content: '▶';
  display: inline-block;
  font-size: 9px;
  color: #6b7280;
  margin-right: 8px;
  transition: transform 0.15s;
}
.runtime-group[open] > .runtime-group-title::before {
  transform: rotate(90deg);
}
.runtime-group-title b { color: #111827; font-size: 13px; }
/* 失败策略子区块：知识库 / 工具各自成块，互不干扰 */
.policy-block {
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  padding: 12px 14px;
  background: #ffffff;
}
.policy-block-title {
  font-size: 12px;
  font-weight: 600;
  color: #374151;
  margin-bottom: 8px;
}
.runtime-group-summary {
  display: flex;
  gap: 6px;
  align-items: center;
  flex-wrap: wrap;
  margin-left: auto;
  font-size: 11px;
  color: #6b7280;
}
.ok-tag, .warn-tag, .muted-tag {
  padding: 2px 8px;
  border-radius: 10px;
  font-size: 11px;
  line-height: 1.4;
  white-space: nowrap;
}
.ok-tag { background: #dcfce7; color: #166534; }
.warn-tag { background: #fef3c7; color: #92400e; }
.muted-tag { background: #f3f4f6; color: #6b7280; }
.task-type-grid { display: flex; gap: 10px; }
.task-type-card {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
  padding: 10px 8px;
  border: 1.5px solid #e5e7eb;
  border-radius: 8px;
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}
.task-type-card:hover { border-color: #c7d2fe; }
.task-type-card.active { border-color: #6366f1; background: #eef2ff; }
.task-type-card input[type="radio"] { display: none; }
.task-type-card b { font-size: 12px; color: #111827; text-align: center; }
.task-type-card .small { text-align: center; line-height: 1.3; }

.collection-checks {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  background: #f9fafb;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
}
</style>
