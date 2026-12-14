<script setup lang="ts">
import { computed } from 'vue';
import { RouterLink, RouterView, useRoute, useRouter } from 'vue-router';
import { useAuthStore } from '@/stores/auth';

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();

const titles: Record<string, string> = {
  dashboard: '工作台',
  apps: '我的应用',
  editor: '应用编辑',
  publish: '发布管理',
  analytics: '数据统计',
  knowledge: '知识库',
  models: '模型管理',
  templates: '应用模板',
  tools: '工具与 MCP',
  workspace: '工作空间',
};

const pageTitle = computed(() => titles[String(route.name)] || '控制台');
const userEmail = computed(() => auth.identity.email || '未登录');
const userRole = computed(() => auth.identity.role || '-');

function isActive(path: string): boolean {
  if (path === '/apps') return route.path.startsWith('/apps');
  return route.path === path;
}

function logout(): void {
  auth.logout();
  router.push('/login');
}
</script>

<template>
  <div class="app-shell">
    <aside class="sidebar">
      <div class="sidebar-brand">
        <span class="brand-mark">C</span>
        <span>ChatBotCreater</span>
      </div>
      <nav class="sidebar-nav">
        <div class="nav-group">
          <div class="nav-group-title">概览</div>
          <RouterLink to="/dashboard" class="nav-item" :class="{ active: isActive('/dashboard') }">
            <span class="nav-icon">▦</span> 工作台
          </RouterLink>
        </div>
        <div class="nav-group">
          <div class="nav-group-title">构建</div>
          <RouterLink to="/apps" class="nav-item" :class="{ active: isActive('/apps') }">
            <span class="nav-icon">◈</span> 我的应用
          </RouterLink>
          <RouterLink to="/templates" class="nav-item" :class="{ active: isActive('/templates') }">
            <span class="nav-icon">▣</span> 应用模板
          </RouterLink>          
          <RouterLink to="/knowledge" class="nav-item" :class="{ active: isActive('/knowledge') }">
            <span class="nav-icon">▤</span> 知识库
          </RouterLink>
          <RouterLink to="/models" class="nav-item" :class="{ active: isActive('/models') }">
            <span class="nav-icon">⚙</span> 模型管理
          </RouterLink>

          <RouterLink to="/tools" class="nav-item" :class="{ active: isActive('/tools') }">
            <span class="nav-icon">🔧</span> 工具与 MCP
          </RouterLink>
        </div>
        <div class="nav-group">
          <div class="nav-group-title">运营</div>
          <RouterLink to="/workspace" class="nav-item" :class="{ active: isActive('/workspace') }">
            <span class="nav-icon">♙</span> 工作空间
          </RouterLink>
        </div>
      </nav>
      <div class="sidebar-footer">
        <div class="user-chip">
          <span class="avatar">{{ userEmail.slice(0, 1).toUpperCase() }}</span>
          <div style="min-width: 0; flex: 1">
            <div class="small" style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">{{ userEmail }}</div>
            <div class="small muted">{{ userRole }}</div>
          </div>
          <button class="btn btn-ghost btn-sm" title="退出登录" @click="logout">退出</button>
        </div>
      </div>
    </aside>
    <div class="main-area">
      <header class="topbar">
        <div class="topbar-title">{{ pageTitle }}</div>
        <a
          class="github-link"
          href="https://github.com/zyjwjck/ChatBotCreater"
          target="_blank"
          rel="noopener noreferrer"
          title="GitHub 仓库"
        >
          <svg viewBox="0 0 16 16" width="22" height="22" fill="currentColor" aria-label="GitHub">
            <path d="M8 0c4.42 0 8 3.58 8 8a8.013 8.013 0 0 1-5.45 7.59c-.4.08-.55-.17-.55-.38 0-.27.01-1.13.01-2.2 0-.75-.25-1.23-.54-1.48 1.78-.2 3.65-.88 3.65-3.95 0-.88-.31-1.59-.82-2.15.08-.2.36-1.02-.08-2.12 0 0-.67-.22-2.2.82-.64-.18-1.32-.27-2-.27-.68 0-1.36.09-2 .27-1.53-1.03-2.2-.82-2.2-.82-.44 1.1-.16 1.92-.08 2.12-.51.56-.82 1.28-.82 2.15 0 3.06 1.86 3.75 3.64 3.95-.23.2-.44.55-.51 1.07-.46.21-1.61.55-2.33-.66-.15-.24-.6-.83-1.23-.82-.67.01-.29.35.36.63.56.21.94.58.94 1.13v.19c0 .36.39.55.63.29l1.9-1.36h.01c.24-.17.51-.45.51-.79 0-.55-.47-.99-1.02-.99-.53 0-.98.44-.98.99 0 .34.17.62.45.79l1.75 1.06c.22.13.28.44.14.65-.15.24-.49.32-.73.17l-2.02-1.23v-.02z"/>
          </svg>
        </a>
      </header>
      <main class="page-content"><RouterView /></main>
    </div>
  </div>
</template>

<style scoped>
.github-link {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 36px;
  height: 36px;
  border-radius: 8px;
  background: #f3f4f6;
  color: #0969da;
  transition: background 0.15s, color 0.15s, transform 0.15s;
}
.github-link:hover {
  background: #0969da;
  color: #fff;
  transform: scale(1.05);
}
</style>
