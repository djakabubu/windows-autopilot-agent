import type { ModelCatalogResponse } from "./modelCatalog";

export interface MascotSettings {
  interactive: boolean;
  autonomous: boolean;
  show_chat: boolean;
  always_on_top: boolean;
}

export interface PersonalityPreset {
  id: string;
  name: string;
  description: string;
  instructions: string;
  step_by_step: boolean;
}

export interface CustomPersonality {
  id: string;
  name: string;
  instructions: string;
  step_by_step: boolean;
}

export interface PersonalityLimits {
  name_max_length: number;
  instructions_max_length: number;
  max_custom: number;
}

export interface PersonalitySettings {
  ok: boolean;
  selected: string;
  custom: CustomPersonality[];
  presets: PersonalityPreset[];
  limits: PersonalityLimits;
}

export type VoiceItemState = "queued" | "speaking" | "finished" | "skipped" | "failed";

export interface VoiceItem {
  id: string;
  kind: "assistant" | "notice" | "error";
  text: string;
  state: VoiceItemState;
  error?: string;
}

export interface VoiceSnapshot {
  enabled: boolean;
  available: boolean;
  engine: string;
  engine_error: string;
  state: "idle" | "queued" | "speaking" | "finished" | "skipped" | "failed";
  current: VoiceItem | null;
  queue: VoiceItem[];
  queue_length: number;
  last_error: string;
  last_event?: { id: string; kind: string; state: VoiceItemState } | null;
}

export interface VoiceSettings {
  ok: boolean;
  enabled: boolean;
  available: boolean;
  engine: string;
  engine_error: string;
  voice: VoiceSnapshot;
}

export interface ConversationMessage {
  id: string;
  kind: "user" | "assistant" | "error" | "notice" | "result";
  text?: string;
  command?: string;
  stdout?: string;
  stderr?: string;
  code?: number;
  duration?: number;
  imageUrl?: string;
  imagePath?: string;
}

export interface ContinueRequest {
  id: string;
  text: string;
  step?: number | null;
}

export interface ConversationSnapshot {
  ok: boolean;
  busy: boolean;
  state?: string;
  messages: ConversationMessage[];
  approval?: Approval | null;
  continue?: ContinueRequest | null;
  mascot_settings: MascotSettings;
  voice?: VoiceSnapshot;
}

export interface Approval {
  id: string;
  command: string;
  reason: string;
  risk: string;
  reasons: string[];
  kind?: string;
}

export interface AgentEvent {
  type: string;
  status?: string;
  text?: string;
  id?: string;
  step?: number;
  accepted?: boolean;
  command?: string;
  reason?: string;
  risk?: string;
  reasons?: string[];
  stdout?: string;
  stderr?: string;
  code?: number;
  duration?: number;
  kind?: string;
  approved?: boolean;
  image?: string;
  imageUrl?: string;
  imagePath?: string;
  message?: ConversationMessage;
  settings?: MascotSettings;
  personality?: Omit<PersonalitySettings, "ok">;
  voice?: VoiceSnapshot;
}

interface OperationResult {
  ok: boolean;
  error?: string;
  message?: ConversationMessage;
  settings?: MascotSettings;
  selected?: string;
  custom?: CustomPersonality[];
  presets?: PersonalityPreset[];
  limits?: PersonalityLimits;
  enabled?: boolean;
  available?: boolean;
  engine?: string;
  engine_error?: string;
  voice?: VoiceSnapshot;
  skipped?: string | null;
}

interface DesktopStatus {
  configured: boolean;
  busy: boolean;
  model: string;
  approval_levels: string[];
  computer_approval_levels: string[];
  vision_model: string;
  mascot_settings: MascotSettings;
  personality: string;
  voice_enabled: boolean;
  voice_available: boolean;
  voice?: VoiceSnapshot;
}

async function request<T>(path: string, body?: object): Promise<T> {
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) {
    throw new Error(result.error ?? `Richiesta non riuscita (${response.status}).`);
  }
  return result;
}

async function operation(path: string, body?: object): Promise<OperationResult> {
  try {
    return await request<OperationResult>(path, body);
  } catch (error) {
    return { ok: false, error: String(error) };
  }
}

export const desktopApi = {
  get_status: () => request<DesktopStatus>("/api/status"),
  get_models: (refresh = false) =>
    request<ModelCatalogResponse>(`/api/models${refresh ? "?refresh=1" : ""}`),
  poll_events: () => request<AgentEvent[]>("/api/events"),
  start_task: (prompt: string) => operation("/api/task", { prompt }),
  cancel_task: () => operation("/api/task/cancel", {}),
  respond_to_approval: (approvalId: string, approved: boolean) =>
    operation("/api/approval", { approvalId, approved }),
  respond_to_continue: (continueId: string) =>
    operation("/api/continue", { continueId }),
  new_conversation: () => operation("/api/conversation", {}),
  set_approval_levels: (levels: string[]) => operation("/api/settings/approvals", { levels }),
  set_computer_approval_levels: (levels: string[]) =>
    operation("/api/settings/computer-approvals", { levels }),
  set_model: (model: string) => operation("/api/settings/model", { model }),
  get_conversation: () => request<ConversationSnapshot>("/api/conversation"),
  set_mascot_settings: (settings: MascotSettings) =>
    operation("/api/settings/mascot", { settings }),
  get_personality: () => request<PersonalitySettings>("/api/settings/personality"),
  set_personality: (personality: { selected: string; custom: CustomPersonality[] }) =>
    operation("/api/settings/personality", personality),
  get_voice_settings: () => request<VoiceSettings>("/api/settings/voice"),
  set_voice_enabled: (enabled: boolean) =>
    operation("/api/settings/voice", { enabled }),
  skip_voice: () => operation("/api/voice/skip", {}),
};
