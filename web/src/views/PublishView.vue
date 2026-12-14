<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { api } from '@/api/client';
import type { Bot, PublishInfo, BotVersion, ChatMessage } from '@/api/types';
import { showToast } from '@/composables/useToast';
import { askConfirm } from '@/composables/useConfirm';
import BaseModal from '@/components/BaseModal.vue';

const route = useRoute();
const router = useRouter();
const botId = computed(() => String(route.params.botId));

const loading = ref(true);
const busy = ref(false);
const info = ref<PublishInfo | null>(null);
const versions = ref<BotVersion[]>([]);
const bot = ref<Bot | null>(null);
const trialMessages = ref<ChatMessage[]>([]);
const trialInput = ref('');
const trialLoading = ref(false);
const sessionId = ref('');

const showAb = ref(false);
const abVersionA = ref('');
const abVersionB = ref('');
const abTraffic = ref(90);
const abSplitBy = ref('user_id');

const isPublished = computed(() => info.value?.status === 'published');

async function load(): Promise<void> {
  loading.value = true;
  try {
    const [publishData, versionData, bots] = await Promise.all([
      api<PublishInfo>(`/api/publish/${botId.value}/info`),
      api<BotVersion[]>(`/api/chatbots/${botId.value}/versions`),
      api<Bot[]>('/api/chatbots'),
    ]);
    info.value = publishData;
    versions.value = versionData;
    bot.value = bots.find((b) => b.id === botId.value) || null;
  } catch (error) {
    showToast(error instanceof Error ? error.message : '加载失败', 'error');
  } finally {
    loading.value = false;
  }
}

async function publishNow(): Promise<void> {
  busy.value = true;
  try {
    await api(`/api/publish/${botId.value}`, { method: 'POST' });
    showToast('发布成功', 'success');
    await load();
  } catch (error) {
    showToast(error instanceof Error ? error.message : '发布失败', 'error');
  } finally {
    busy.value = false;
  }
}

async function unpublish(): Promise<void> {
  if (!await askConfirm('下架后公开链接和 API Key 将不可用，确认吗？', '下架 ChatBot')) return;
  busy.value = true;
  try {
    await api(`/api/unpublish/${botId.value}`, { method: 'POST' });
    showToast('已下架', 'success');
    await load();
  } catch (error) {
    showToast(error instanceof Error ? error.message : '操作失败', 'error');
  } finally {
    busy.value = false;
  }
}

async function runTests(): Promise<void> {
  busy.value = true;
  try {
    const result = await api<{ passed?: number; failed?: number; results?: unknown[] }>(
      `/api/chatbots/${botId.value}/test-cases/run`, { method: 'POST' },
    );
    showToast(`测试完成：通过 ${result.passed ?? 0}，失败 ${result.failed ?? 0}`, 'success');
  } catch (error) {
    showToast(error instanceof Error ? error.message : '测试失败', 'error');
  } finally {
    busy.value = false;
  }
}

async function generateKey(): Promise<void> {
  try {
    const result = await api<{ key: string }>(`/api/chatbots/${botId.value}/api-keys`, {
      method: 'POST',
      body: { name: `key-${Date.now()}` },
    });
    await navigator.clipboard.writeText(result.key).catch(() => undefined);
    showToast('API Key 已生成并复制，请妥善保存', 'success');
    await load();
  } catch (error) {
    showToast(error instanceof Error ? error.message : '生成失败', 'error');
  }
}

async function revokeKey(keyId: string): Promise<void> {
  if (!await askConfirm('确认撤销该 API Key？', '撤销 API Key')) return;
  try {
    await api(`/api/api-keys/${keyId}`, { method: 'DELETE' });
    showToast('已撤销', 'success');
    await load();
  } catch (error) {
    showToast(error instanceof Error ? error.message : '操作失败', 'error');
  }
}

async function createAb(): Promise<void> {
  if (!abVersionA.value || !abVersionB.value) {
    showToast('请选择两个版本', 'error');
    return;
  }
  try {
    await api(`/api/chatbots/${botId.value}/ab-tests`, {
      method: 'POST',
      body: {
        version_a_id: abVersionA.value,
        version_b_id: abVersionB.value,
        traffic_a: abTraffic.value,
        split_by: abSplitBy.value,
      },
    });
    showAb.value = false;
    showToast('AB 实验已创建', 'success');
    await load();
  } catch (error) {
    showToast(error instanceof Error ? error.message : '创建失败', 'error');
  }
}

async function stopAb(): Promise<void> {
  if (!info.value?.ab_test) return;
  try {
    await api(`/api/ab-tests/${info.value.ab_test.id}/stop`, { method: 'POST' });
    showToast('实验已停止', 'success');
    await load();
  } catch (error) {
    showToast(error instanceof Error ? error.message : '操作失败', 'error');
  }
}

async function copyText(text: string): Promise<void> {
  if (!text) {
    showToast('暂无可复制内容', 'error');
    return;
  }
  await navigator.clipboard.writeText(text).catch(() => undefined);
  showToast('已复制', 'success');
}

async function sendTrial(): Promise<void> {
  const message = trialInput.value.trim();
  if (!message) return;
  trialInput.value = '';
  trialMessages.value.push({ role: 'user', content: message });
  trialLoading.value = true;
  try {
    const identifier = info.value?.slug || botId.value;
    const result = await api<{ response: string }>(`/api/public/chat/${identifier}`, {
      method: 'POST',
      body: { message, user_id: sessionId.value || 'preview-user', session_id: sessionId.value || undefined },
    });
    trialMessages.value.push({ role: 'assistant', content: result.response || '无响应' });
  } catch (error) {
    trialMessages.value.push({
      role: 'assistant',
      content: `出错了：${error instanceof Error ? error.message : '未知错误'}`,
    });
  } finally {
    trialLoading.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div>
    <div class="page-header">
      <button class="btn btn-outline btn-sm mb-16" @click="router.push('/apps')">← 返回列表</button>
      <h1>发布管理</h1>
      <p>发布渠道、AB 实验与线上体验（版本管理已移至编辑器顶部）</p>
    </div>

    <div v-if="loading" class="card">加载中...</div>
    <template v-else-if="info">
      <div class="publish-layout">
        <div>
          <div class="card mb-16">
            <div class="between">
              <div>
                <div class="card-title" style="margin-bottom: 4px">{{ bot?.name || 'ChatBot' }}</div>
                <div class="muted small">
                  当前版本 {{ info.version_no ? 'v' + info.version_no : '未发布' }} · 状态
                  <span class="badge" :class="'badge-' + info.status">{{ info.status }}</span>
                </div>
              </div>
              <div class="row">
                <button v-if="isPublished" class="btn btn-outline" :disabled="busy" @click="unpublish">下架</button>
                <button v-else class="btn btn-primary" :disabled="busy" @click="publishNow">发布</button>
                <button class="btn btn-outline" :disabled="busy" @click="runTests">发布前测试</button>
              </div>
            </div>
          </div>

          <div class="card mb-16">
            <div class="card-title">发布渠道</div>
            <div class="channel-row">
              <div>
                <b>Web URL</b>
                <div class="channel-value">{{ info.chat_url || '发布后生成' }}</div>
              </div>
              <button class="btn btn-outline btn-sm" @click="copyText(info.chat_url)">复制</button>
            </div>
            <div class="channel-row">
              <div>
                <b>嵌入代码</b>
                <div class="channel-value">{{ info.embed_code || '发布后生成' }}</div>
              </div>
              <button class="btn btn-outline btn-sm" @click="copyText(info.embed_code)">复制</button>
            </div>
            <div class="channel-row">
              <div>
                <b>API Key</b>
                <div class="muted small">当前 {{ info.api_keys.length }} 个</div>
              </div>
              <button class="btn btn-primary btn-sm" @click="generateKey">生成 Key</button>
            </div>
            <div v-for="key in info.api_keys" :key="key.id" class="kv-row">
              <span>{{ key.name }}</span>
              <span class="row">
                <span class="muted small">{{ key.last_used_at || '未使用' }}</span>
                <button class="btn btn-ghost btn-sm" @click="revokeKey(key.id)">撤销</button>
              </span>
            </div>
          </div>

          <div class="card">
            <div class="card-title">AB 测试</div>
            <template v-if="info.ab_test">
              <div class="kv-row"><span class="kv-key">实验 ID</span><span>{{ info.ab_test.id }}</span></div>
              <div class="kv-row"><span class="kv-key">流量 A / B</span><span>{{ info.ab_test.traffic_a }}% / {{ 100 - info.ab_test.traffic_a }}%</span></div>
              <div class="kv-row"><span class="kv-key">分流键</span><span>{{ info.ab_test.split_by }}</span></div>
              <button class="btn btn-danger btn-sm mt-16" @click="stopAb">停止实验</button>
            </template>
            <template v-else>
              <div class="muted small mb-16">尚无运行中的 AB 实验。</div>
              <button class="btn btn-primary btn-sm" @click="showAb = true">创建 AB 实验</button>
            </template>
          </div>
        </div>

        <div class="card">
          <div class="card-title">发布页体验</div>
          <div class="chat-shell" style="height: 460px">
            <div class="chat-header">{{ bot?.name || 'ChatBot' }} · {{ isPublished ? '已发布版本' : '未发布' }}</div>
            <div class="chat-messages">
              <div v-if="trialMessages.length === 0" class="muted small center">
                {{ isPublished ? '当前使用线上发布版本对话' : '发布后可体验线上版本' }}
              </div>
              <div v-for="(message, index) in trialMessages" :key="index" class="chat-bubble" :class="message.role">
                {{ message.content }}
              </div>
              <div v-if="trialLoading" class="small muted">思考中...</div>
            </div>
            <div class="chat-input">
              <input v-model="trialInput" placeholder="发送消息..." :disabled="!isPublished" @keypress.enter="sendTrial" />
              <button class="btn btn-primary" :disabled="!isPublished || trialLoading" @click="sendTrial">发送</button>
            </div>
          </div>
          <div class="form-item mt-16">
            <label class="form-label">体验用户标识（用于 AB 分流）</label>
            <input v-model="sessionId" class="input" placeholder="默认 preview-user" />
          </div>
          <iframe
            v-if="info.embed_url"
            :src="info.embed_url"
            style="width: 100%; height: 200px; border: 1px solid var(--border); border-radius: 8px; margin-top: 12px"
            title="embed preview"
          ></iframe>
        </div>
      </div>

      <BaseModal v-if="showAb" title="创建 AB 实验" confirm-text="创建" @close="showAb = false" @confirm="createAb">
        <div class="form-item">
          <label class="form-label">版本 A</label>
          <select v-model="abVersionA" class="select">
            <option value="">请选择</option>
            <option v-for="version in versions" :key="version.id" :value="version.id">v{{ version.version_no }} - {{ version.change_note }}</option>
          </select>
        </div>
        <div class="form-item">
          <label class="form-label">版本 B</label>
          <select v-model="abVersionB" class="select">
            <option value="">请选择</option>
            <option v-for="version in versions" :key="version.id" :value="version.id">v{{ version.version_no }} - {{ version.change_note }}</option>
          </select>
        </div>
        <div class="form-item">
          <label class="form-label">A 组流量（%）</label>
          <input v-model.number="abTraffic" class="input" type="number" min="0" max="100" />
        </div>
        <div class="form-item">
          <label class="form-label">分流键</label>
          <select v-model="abSplitBy" class="select">
            <option value="user_id">user_id</option>
            <option value="session_id">session_id</option>
            <option value="api_key">api_key</option>
          </select>
        </div>
      </BaseModal>
    </template>
  </div>
</template>
