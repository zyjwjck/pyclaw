export interface AuthResponse {
  token: string;
  email: string;
  role: string;
}

export interface User {
  id: string;
  email: string;
  role: string;
}

export type IntentRecognitionMode = 'single' | 'multi';
export type AggregationMode = 'primary_with_supplement' | 'concatenate' | 'summarize';
export type TaskType = 'chat' | 'rag' | 'agent_rag';

export interface BotConfig {
  rag_preset?: string;
  intent_recognition_mode?: IntentRecognitionMode;
  intent_instructions?: string;
  aggregation_mode?: AggregationMode;
  allow_multi_scene?: boolean;
  handoff_enabled?: boolean;
  suggestion_enabled?: boolean;
  sensitive_words?: string[];
  sensitive_input_policy?: string;
  sensitive_output_policy?: string;
  handoff_wait_time?: number;
  agent_rag_enabled?: boolean;
  [key: string]: unknown;
}

export interface Bot {
  id: string;
  name: string;
  description: string;
  config: BotConfig;
  draft_config: BotConfig | null;
  config_version: number;
  publish_status: string;
  slug: string | null;
  published_version_id: string | null;
}

export interface Scene {
  id: string;
  scene_id?: string;
  bot_id?: string;
  name: string;
  description?: string;
  system_prompt: string;
  task_type?: TaskType;
  llm_model_id?: string | null;
  kb_id?: string | null;
  is_fallback: boolean;
}

export interface AppTemplate {
  id: string;
  name: string;
  description: string;
  icon?: string;
  config?: Record<string, unknown>;
  scenes?: Array<{ name: string; description?: string; task_type?: string }>;
}

export type ModelType = 'llm' | 'embedding' | 'rerank';

export interface LLMModel {
  id: string;
  name: string;
  base_url: string;
  model_name: string;
  model_type: ModelType;
  supports_vision: boolean;
}

export interface KnowledgeBase {
  id: string;
  name: string;
  description: string;
  access_scope?: { type: string; values?: string[] };
  is_enabled?: boolean;
  [key: string]: unknown;
}

export interface RagDocument {
  id: string;
  kb_id: string;
  name: string;
  status: string;
  chunk_count: number;
  [key: string]: unknown;
}

export interface BotVersion {
  id: string;
  version_no: number;
  change_note: string;
  created_at: string;
  config?: Record<string, unknown>;
  scenes?: Array<Record<string, unknown>>;
  [key: string]: unknown;
}

export interface ApiKey {
  id: string;
  name: string;
  last_used_at: string | null;
  created_at?: string;
  [key: string]: unknown;
}

export interface AbExperiment {
  id: string;
  traffic_a: number;
  split_by: string;
  [key: string]: unknown;
}

export interface PublishInfo {
  bot_id: string;
  slug: string | null;
  status: string;
  version_id: string | null;
  version_no: number | null;
  chat_url: string;
  embed_url: string;
  embed_code: string;
  api_keys: ApiKey[];
  ab_test: AbExperiment | null;
}

export interface Tool {
  id: string;
  name: string;
  type: string;
  method?: string;
  config: Record<string, unknown>;
  [key: string]: unknown;
}

export interface HandoffItem {
  id: string;
  bot_id: string;
  status: string;
  summary: string;
  [key: string]: unknown;
}

export interface AuditLog {
  id: string;
  action: string;
  resource_type: string;
  resource_id: string;
  detail: string;
  created_at: string;
}

export interface DashboardData {
  total_requests?: number;
  total_messages?: number;
  total_sessions?: number;
  [key: string]: unknown;
}

export interface TrendPoint {
  date: string;
  value: number;
  [key: string]: unknown;
}

export interface ChatMessage {
  role: 'user' | 'assistant';
  content: string;
  debug?: Record<string, unknown>;
}

export interface ConfigTemplate {
  id: string;
  name: string;
  description: string;
  [key: string]: unknown;
}
