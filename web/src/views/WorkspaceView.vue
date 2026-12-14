<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { api } from '@/api/client';
import type { User, HandoffItem, AuditLog } from '@/api/types';
import { useAuthStore } from '@/stores/auth';
import { showToast } from '@/composables/useToast';
import { askConfirm } from '@/composables/useConfirm';
import BaseModal from '@/components/BaseModal.vue';

const auth = useAuthStore();
interface SensitiveWordCollection {
  id: string;
  name: string;
  words: string[];
  word_count: number;
}

const members = ref<User[]>([]);
const queue = ref<HandoffItem[]>([]);
const auditLogs = ref<AuditLog[]>([]);
const collections = ref<SensitiveWordCollection[]>([]);
const loading = ref(true);
const showInvite = ref(false);
const inviteEmail = ref('');
const inviteRole = ref('member');
const inviteToken = ref('');
const showCollectionModal = ref(false);
const editingCollection = ref<SensitiveWordCollection | null>(null);
const collectionName = ref('');
const collectionWords = ref('');

async function load(): Promise<void> {
  loading.value = true;
  try {
    const [memberData, queueData, logData, collectionData] = await Promise.all([
      api<User[]>('/api/workspace/members'),
      api<HandoffItem[]>('/api/handoff/queue').catch(() => []),
      api<AuditLog[]>('/api/audit-logs').catch(() => []),
      api<SensitiveWordCollection[]>('/api/sensitive-word-collections').catch(() => []),
    ]);
    members.value = memberData;
    queue.value = queueData;
    auditLogs.value = logData;
    collections.value = collectionData;
  } catch (error) {
    showToast(error instanceof Error ? error.message : '加载失败', 'error');
  } finally {
    loading.value = false;
  }
}

function openCreateCollection(): void {
  editingCollection.value = null;
  collectionName.value = '';
  collectionWords.value = '';
  showCollectionModal.value = true;
}

function openEditCollection(c: SensitiveWordCollection): void {
  editingCollection.value = c;
  collectionName.value = c.name;
  collectionWords.value = c.words.join('\n');
  showCollectionModal.value = true;
}

async function saveCollection(): Promise<void> {
  const name = collectionName.value.trim();
  if (!name) {
    showToast('请输入集合名称', 'error');
    return;
  }
  const words = collectionWords.value
    .split(/[,，\n]/).map((w) => w.trim()).filter(Boolean);
  try {
    if (editingCollection.value) {
      await api(`/api/sensitive-word-collections/${editingCollection.value.id}`, {
        method: 'PUT',
        body: { name, words },
      });
      showToast('集合已更新', 'success');
    } else {
      await api('/api/sensitive-word-collections', {
        method: 'POST',
        body: { name, words },
      });
      showToast('集合已创建', 'success');
    }
    showCollectionModal.value = false;
    await load();
  } catch (error) {
    showToast(error instanceof Error ? error.message : '保存失败', 'error');
  }
}

async function deleteCollection(c: SensitiveWordCollection): Promise<void> {
  const ok = await askConfirm(`确定删除集合「${c.name}」？引用它的机器人将不再拦截该集合的词。`, '删除集合');
  if (!ok) return;
  try {
    await api(`/api/sensitive-word-collections/${c.id}`, { method: 'DELETE' });
    showToast('集合已删除', 'success');
    await load();
  } catch (error) {
    showToast(error instanceof Error ? error.message : '删除失败', 'error');
  }
}

async function invite(): Promise<void> {
  if (!inviteEmail.value.trim()) {
    showToast('请输入邮箱', 'error');
    return;
  }
  try {
    const result = await api<{ invite_token: string }>('/api/workspace/invite', {
      method: 'POST',
      body: { email: inviteEmail.value.trim(), role: inviteRole.value },
    });
    inviteToken.value = result.invite_token;
    await navigator.clipboard.writeText(result.invite_token).catch(() => undefined);
    showToast('邀请已创建，Token 已复制', 'success');
    await load();
  } catch (error) {
    showToast(error instanceof Error ? error.message : '邀请失败', 'error');
  }
}

async function changeRole(member: User, role: string): Promise<void> {
  try {
    await api(`/api/workspace/members/${member.id}/role`, {
      method: 'PUT',
      body: { role },
    });
    showToast('角色已更新', 'success');
    await load();
  } catch (error) {
    showToast(error instanceof Error ? error.message : '更新失败', 'error');
  }
}

async function takeQueue(id: string): Promise<void> {
  try {
    await api(`/api/handoff/${id}/take`, { method: 'POST' });
    showToast('已接管', 'success');
    await load();
  } catch (error) {
    showToast(error instanceof Error ? error.message : '操作失败', 'error');
  }
}

async function resolveQueue(id: string): Promise<void> {
  try {
    await api(`/api/handoff/${id}/resolve`, { method: 'POST' });
    showToast('已标记完成', 'success');
    await load();
  } catch (error) {
    showToast(error instanceof Error ? error.message : '操作失败', 'error');
  }
}

const canManage = () => auth.identity.role === 'owner' || auth.identity.role === 'admin';

onMounted(load);
</script>

<template>
  <div>
    <div class="page-header between">
      <div>
        <h1>工作空间</h1>
        <p>成员与权限、人工介入队列、操作审计</p>
      </div>
      <button v-if="auth.identity.role === 'owner'" class="btn btn-primary" @click="showInvite = true">+ 邀请成员</button>
    </div>

    <div v-if="loading" class="card">加载中...</div>
    <template v-else>
      <div class="grid-2 mb-16">
        <div class="card">
          <div class="card-title">成员列表</div>
          <div v-for="member in members" :key="member.id" class="kv-row">
            <div>
              <div>{{ member.email }}</div>
              <div class="small muted">{{ member.id }}</div>
            </div>
            <select
              v-if="canManage()"
              class="select"
              style="width: 110px"
              :value="member.role"
              @change="changeRole(member, ($event.target as HTMLSelectElement).value)"
            >
              <option value="owner">owner</option>
              <option value="admin">admin</option>
              <option value="member">member</option>
            </select>
            <span v-else class="badge">{{ member.role }}</span>
          </div>
        </div>

        <div class="card">
          <div class="card-title">人工介入队列</div>
          <div v-if="queue.length === 0" class="empty small">暂无待处理会话</div>
          <div v-for="item in queue" :key="String(item.id)" class="mb-16" style="border-bottom: 1px solid var(--border); padding-bottom: 12px">
            <div class="between">
              <div>
                <div class="small">{{ item.summary || '用户请求人工介入' }}</div>
                <div class="small muted">{{ item.bot_id }} · {{ item.status }}</div>
              </div>
              <div class="row">
                <button v-if="item.status === 'pending'" class="btn btn-primary btn-sm" @click="takeQueue(String(item.id))">接管</button>
                <button v-else class="btn btn-outline btn-sm" @click="resolveQueue(String(item.id))">完成</button>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div class="card mb-16">
        <div class="between mb-16">
          <div class="card-title" style="margin: 0">敏感词集合</div>
          <button class="btn btn-primary btn-sm" @click="openCreateCollection">+ 新建集合</button>
        </div>
        <p class="muted small mb-16">工作空间全局维护的敏感词库，机器人编辑页可直接引用；集合更新后所有引用它的机器人即时生效，无需逐个修改。</p>
        <div v-if="collections.length === 0" class="empty small">暂无集合，新建一个即可在机器人配置中引用</div>
        <div v-for="c in collections" :key="String(c.id)" class="kv-row" style="align-items: flex-start">
          <div style="flex: 1">
            <div style="font-weight: 600">{{ c.name }}</div>
            <div class="small muted" style="max-height: 64px; overflow: auto">
              {{ c.words.join('、') || '（空）' }}
            </div>
          </div>
          <div class="row" style="gap: 6px">
            <button class="btn btn-ghost btn-sm" @click="openEditCollection(c)">编辑</button>
            <button class="btn btn-ghost btn-sm" style="color:#b91c1c" @click="deleteCollection(c)">删除</button>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-title">审计日志</div>
        <table class="table">
          <thead><tr><th>时间</th><th>操作</th><th>资源</th><th>详情</th></tr></thead>
          <tbody>
            <tr v-for="log in auditLogs" :key="log.id">
              <td class="small">{{ log.created_at }}</td>
              <td><span class="badge">{{ log.action }}</span></td>
              <td class="small">{{ log.resource_type }} / {{ log.resource_id }}</td>
              <td class="small muted">{{ log.detail }}</td>
            </tr>
          </tbody>
        </table>
        <div v-if="auditLogs.length === 0" class="empty small">暂无审计记录</div>
      </div>
    </template>

    <BaseModal v-if="showInvite" title="邀请成员" confirm-text="生成邀请" @close="showInvite = false" @confirm="invite">
      <div class="form-item">
        <label class="form-label">成员邮箱</label>
        <input v-model="inviteEmail" class="input" type="email" />
      </div>
      <div class="form-item">
        <label class="form-label">角色</label>
        <select v-model="inviteRole" class="select">
          <option value="admin">admin</option>
          <option value="member">member</option>
        </select>
      </div>
      <div v-if="inviteToken" class="card" style="padding: 12px">
        <div class="small muted mb-8">邀请 Token（已复制，发给被邀请人注册时填写）</div>
        <div class="small" style="word-break: break-all; font-family: monospace">{{ inviteToken }}</div>
      </div>
    </BaseModal>

    <BaseModal
      v-if="showCollectionModal"
      :title="editingCollection ? `编辑集合 · ${editingCollection.name}` : '新建敏感词集合'"
      confirm-text="保存"
      @close="showCollectionModal = false"
      @confirm="saveCollection"
    >
      <div class="form-item">
        <label class="form-label">集合名称</label>
        <input v-model="collectionName" class="input" placeholder="例如：电商违禁词" />
      </div>
      <div class="form-item">
        <label class="form-label">敏感词列表（逗号或换行分隔）</label>
        <textarea v-model="collectionWords" class="textarea" rows="8" placeholder="每行一个词，或用逗号分隔"></textarea>
        <div class="form-hint">被引用的机器人将自动拦截这些词；支持增删，已引用的机器人即时生效。</div>
      </div>
    </BaseModal>
  </div>
</template>
