import { FormEvent, useEffect, useRef, useState } from "react";
import Mascot from "./Mascot";
import MarkdownMessage from "./MarkdownMessage";
import ModelSelector from "./ModelSelector";
import type { MascotState, MascotVariant } from "./mascotState";
import type { CatalogModel } from "./modelCatalog";
import { desktopApi } from "./api";
import type {
  ContinueRequest,
  ConversationMessage,
  CustomPersonality,
  MascotSettings,
  PersonalitySettings,
  VoiceSnapshot,
} from "./api";
type MessageId = string | number;
type Message =
  | { id: MessageId; kind: "user" | "assistant" | "error" | "notice"; text: string }
  | {
      id: MessageId;
      kind: "result";
      command: string;
      stdout: string;
      stderr: string;
      code: number;
      duration: number;
      image?: string;
      imagePath?: string;
    };
type NewMessage =
  | { kind: "user" | "assistant" | "error" | "notice"; text: string }
  | {
      kind: "result";
      command: string;
      stdout: string;
      stderr: string;
      code: number;
      duration: number;
      image?: string;
      imagePath?: string;
    };

type IconName =
  | "history"
  | "settings"
  | "plus"
  | "close"
  | "alert"
  | "chevronRight"
  | "send"
  | "stop";

// Small inline SVG icon set shared by the restyled Winzi UI (no icon dependency).
function Icon({ name }: { name: IconName }) {
  return (
    <svg
      className="icon"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {name === "history" && (
        <>
          <path d="M3.5 12a8.5 8.5 0 1 0 2.6-6.1" />
          <path d="M3.5 4.5v4h4" />
          <path d="M12 7.5V12l3 2" />
        </>
      )}
      {name === "settings" && (
        <>
          <path d="M4 7h8" />
          <path d="M16 7h4" />
          <circle cx="14" cy="7" r="2" />
          <path d="M4 12h2" />
          <path d="M10 12h10" />
          <circle cx="8" cy="12" r="2" />
          <path d="M4 17h6" />
          <path d="M14 17h6" />
          <circle cx="12" cy="17" r="2" />
        </>
      )}
      {name === "plus" && <path d="M12 5v14M5 12h14" />}
      {name === "close" && <path d="M6 6l12 12M18 6 6 18" />}
      {name === "alert" && (
        <>
          <path d="M10.3 4.2 2.9 17.1A1.4 1.4 0 0 0 4.1 19h15.8a1.4 1.4 0 0 0 1.2-1.9L13.7 4.2a2 2 0 0 0-3.4 0Z" />
          <path d="M12 9v4.5" />
          <path d="M12 16.8v.2" />
        </>
      )}
      {name === "chevronRight" && <path d="m9 6 6 6-6 6" />}
      {name === "send" && (
        <>
          <path d="M21 3 10 14" />
          <path d="M21 3 14.5 21l-4.5-7-7-4.5L21 3Z" />
        </>
      )}
      {name === "stop" && <rect x="6.5" y="6.5" width="11" height="11" rx="2.5" />}
    </svg>
  );
}

const DEFAULT_MASCOT_SETTINGS: MascotSettings = {
  interactive: true,
  autonomous: false,
  show_chat: true,
  always_on_top: true,
};

function mapServerMessage(message: ConversationMessage): Message {
  const id = message.id || crypto.randomUUID();
  if (message.kind === "result") {
    return {
      id,
      kind: "result",
      command: message.command ?? "",
      stdout: message.stdout ?? "",
      stderr: message.stderr ?? "",
      code: message.code ?? 1,
      duration: message.duration ?? 0,
      image: message.imageUrl,
      imagePath: message.imagePath,
    };
  }
  return {
    id,
    kind: message.kind,
    text: message.text ?? "",
  };
}

interface Approval {
  id: string;
  command: string;
  reason: string;
  risk: string;
  reasons: string[];
  kind?: string;
}

type ActivityStatus = "completed" | "failed" | "not-executed";

interface ActivityStep {
  id: MessageId;
  title: string;
  resultMessageId: MessageId;
  descriptionMessageId: MessageId | null;
  status: ActivityStatus;
}

interface SavedConversation {
  id: string;
  title: string;
  updatedAt: number;
  messages: Message[];
  activitySteps?: ActivityStep[];
}

function getActivityTitle(description: string | null, command: string, status: ActivityStatus) {
  const cleanDescription = (description ?? "")
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/[*_#>~]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  if (cleanDescription) {
    const firstSentence = cleanDescription.match(/^.{1,100}?[.!?](?:\s|$)/)?.[0]?.trim();
    const title = firstSentence || cleanDescription;
    return title.length > 100 ? `${title.slice(0, 97).trimEnd()}…` : title;
  }
  if (status === "not-executed") return "Comando rifiutato: non è stato eseguito";
  if (status === "failed") return "Comando non riuscito";
  const conciseCommand = command.replace(/\s+/g, " ").trim();
  return `Comando completato: ${conciseCommand.slice(0, 74)}${conciseCommand.length > 74 ? "…" : ""}`;
}

function getActivitySteps(messages: Message[]): ActivityStep[] {
  let latestAssistant: Message | null = null;
  const steps: ActivityStep[] = [];
  for (const message of messages) {
    if (message.kind === "assistant") {
      latestAssistant = message;
    } else if (message.kind === "user") {
      latestAssistant = null;
    } else if (message.kind === "result") {
      const status: ActivityStatus = message.code === 125
        ? "not-executed"
        : message.code === 0 ? "completed" : "failed";
      steps.push({
        id: message.id,
        title: getActivityTitle(latestAssistant?.kind === "assistant" ? latestAssistant.text : null, message.command, status),
        resultMessageId: message.id,
        descriptionMessageId: latestAssistant?.kind === "assistant" ? latestAssistant.id : null,
        status,
      });
      latestAssistant = null;
    }
  }
  return steps;
}

const HISTORY_KEY = "winzi.conversations.v1";
const SETTINGS_KEY = "winzi.settings.v1";
const greeting: Message = { id: "greeting", kind: "assistant", text: "Ciao, sono Winzi! Cosa vuoi fare?" };
const suggestedPrompts = [
  {
    title: "Controllare lo spazio libero",
    prompt: "Quanto spazio libero c'è sul disco C:? Controlla e spiegami il risultato, senza modificare file.",
  },
  {
    title: "Capire un messaggio di errore",
    prompt: "Aiutami a capire questo messaggio di errore: [incolla qui il testo]",
  },
  {
    title: "Trovare un'impostazione di Windows",
    prompt: "Guidami per trovare l'impostazione di Windows che controlla gli aggiornamenti, senza installare nulla.",
  },
  {
    title: "Controllare la versione di Windows",
    prompt: "Controlla quale versione di Windows uso e spiegami dove riceve supporto e aggiornamenti, senza cambiare impostazioni.",
  },
  {
    title: "Verificare la batteria",
    prompt: "Se questo PC ha una batteria, controllane lo stato e spiegami il risultato senza cambiare nulla.",
  },
  {
    title: "Controllare la connessione Wi-Fi",
    prompt: "Controlla se il Wi-Fi è connesso e mostrami solo il nome della rete e lo stato, senza rivelare password o altri dettagli.",
  },
  {
    title: "Vedere cosa parte all'avvio",
    prompt: "Aiutami a vedere quali app sono configurate per partire con Windows. Non disattivare né modificare nulla.",
  },
  {
    title: "Controllare gli aggiornamenti",
    prompt: "Controlla se Windows segnala aggiornamenti in sospeso e spiegami dove verificarli. Non scaricare né installare nulla.",
  },
  {
    title: "Verificare una stampante",
    prompt: "Controlla quali stampanti risultano installate e qual è quella predefinita, senza stampare o cambiare impostazioni.",
  },
  {
    title: "Fare ordine nei file",
    prompt: "Suggeriscimi un modo sicuro per liberare spazio sul PC, prima controllando cosa occupa spazio e senza eliminare nulla.",
  },
];

function pickSuggestedPrompts() {
  const shuffled = [...suggestedPrompts];
  for (let index = shuffled.length - 1; index > 0; index -= 1) {
    const swapIndex = Math.floor(Math.random() * (index + 1));
    [shuffled[index], shuffled[swapIndex]] = [shuffled[swapIndex], shuffled[index]];
  }
  return shuffled.slice(0, 3);
}

function loadConversations(): SavedConversation[] {
  try {
    const value = JSON.parse(localStorage.getItem(HISTORY_KEY) ?? "[]");
    return Array.isArray(value) ? value.filter((item) => item && Array.isArray(item.messages)) : [];
  } catch {
    return [];
  }
}

function loadSettings(): {
  theme: "light" | "dark";
  approvalLevels: string[];
  computerApprovalLevels: string[];
} {
  const levels = ["SAFE", "CAUTION", "DANGEROUS"];
  try {
    const value = JSON.parse(localStorage.getItem(SETTINGS_KEY) ?? "{}");
    return {
      theme: value.theme === "dark" ? "dark" : "light",
      approvalLevels: Array.isArray(value.approvalLevels)
        ? value.approvalLevels.filter((level: string) => levels.includes(level))
        : levels,
      computerApprovalLevels: Array.isArray(value.computerApprovalLevels)
        ? value.computerApprovalLevels.filter((level: string) => levels.includes(level))
        : levels,
    };
  } catch {
    return { theme: "light", approvalLevels: levels, computerApprovalLevels: levels };
  }
}

const stateLabels: Record<MascotState, string> = {
  idle: "Ci sono. Cosa vuoi fare?",
  thinking: "Sto controllando la tua richiesta…",
  speaking: "Ti sto spiegando cosa fare…",
  acting: "Sto lavorando sul computer…",
  approval: "Prima di procedere, decidi tu.",
  success: "Fatto. Vuoi fare altro?",
  error: "C'è stato un problema.",
};

function getWelcomeCopy(state: MascotState, hour = new Date().getHours()) {
  if (state !== "idle") {
    const statusCopy: Record<Exclude<MascotState, "idle">, { title: string; subtitle: string }> = {
      thinking: { title: "Ci sto pensando.", subtitle: "Controllo la richiesta con calma." },
      speaking: { title: "Ecco cosa ho trovato.", subtitle: "Ti spiego tutto, un passo alla volta." },
      acting: { title: "Me ne occupo.", subtitle: "Sto eseguendo ciò che hai richiesto." },
      approval: { title: "Mi fermo qui.", subtitle: "Prima di procedere, aspetto la tua conferma." },
      success: { title: "Fatto!", subtitle: "Se vuoi, possiamo fare altro." },
      error: { title: "Qualcosa non è andato.", subtitle: "Vediamo insieme come risolvere." },
    };
    return statusCopy[state];
  }

  if (hour >= 5 && hour < 12) return { title: "Buongiorno!", subtitle: "Ci sono, un passo alla volta." };
  if (hour >= 12 && hour < 18) return { title: "Buon pomeriggio!", subtitle: "Ci sono, un passo alla volta." };
  if (hour >= 18 && hour < 23) return { title: "Buonasera!", subtitle: "Ci sono, un passo alla volta." };
  return { title: "Buonanotte!", subtitle: "Se hai bisogno, sono qui." };
}

function App() {
  const initialSettings = useRef(loadSettings());
  const [messages, setMessages] = useState<Message[]>([greeting]);
  const [visibleSuggestions, setVisibleSuggestions] = useState(pickSuggestedPrompts);
  const activitySteps = getActivitySteps(messages);
  const activityRef = useRef<HTMLDivElement>(null);
  const [conversations, setConversations] = useState<SavedConversation[]>(loadConversations);
  const [activeConversationId, setActiveConversationId] = useState<string>(() => crypto.randomUUID());
  const [readOnly, setReadOnly] = useState(false);
  const [openPanel, setOpenPanel] = useState<"history" | "settings" | null>(null);
  const [approvalLevels, setApprovalLevels] = useState<string[]>(initialSettings.current.approvalLevels);
  const [computerApprovalLevels, setComputerApprovalLevels] = useState<string[]>(
    initialSettings.current.computerApprovalLevels,
  );
  const [settingsReady, setSettingsReady] = useState(false);
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [pendingContinue, setPendingContinue] = useState<ContinueRequest | null>(null);
  const [continueSending, setContinueSending] = useState(false);
  const continueSendingRef = useRef(false);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const cancellingRef = useRef(false);
  const [connected, setConnected] = useState(false);
  const [configured, setConfigured] = useState(false);
  const [connectionError, setConnectionError] = useState("");
  const [model, setModel] = useState("");
  const [modelDraft, setModelDraft] = useState("");
  const [modelSaving, setModelSaving] = useState(false);
  const [modelCatalog, setModelCatalog] = useState<CatalogModel[]>([]);
  const [modelCatalogLoading, setModelCatalogLoading] = useState(false);
  const [modelCatalogError, setModelCatalogError] = useState("");
  const [modelCatalogStale, setModelCatalogStale] = useState(false);
  const [modelCatalogFetchedAt, setModelCatalogFetchedAt] = useState<string | null>(null);
  const [theme, setTheme] = useState<"light" | "dark">(initialSettings.current.theme);
  const [mascotSettings, setMascotSettings] = useState<MascotSettings>(DEFAULT_MASCOT_SETTINGS);
  const [mascotSaving, setMascotSaving] = useState(false);
  const [voice, setVoice] = useState<VoiceSnapshot | null>(null);
  const [voiceSaving, setVoiceSaving] = useState(false);
  const [voiceError, setVoiceError] = useState("");
  const [voiceNotice, setVoiceNotice] = useState("");
  const [voiceSkipping, setVoiceSkipping] = useState(false);
  const [personality, setPersonality] = useState<PersonalitySettings | null>(null);
  const [personalitySaving, setPersonalitySaving] = useState(false);
  const [personalityError, setPersonalityError] = useState("");
  const [personalityNotice, setPersonalityNotice] = useState("");
  const [personalityForm, setPersonalityForm] = useState<{
    mode: "add" | "edit";
    id?: string;
    name: string;
    instructions: string;
    stepByStep: boolean;
  } | null>(null);
  const [personalityFormError, setPersonalityFormError] = useState("");
  const [personalityDeleteId, setPersonalityDeleteId] = useState<string | null>(null);
  const [mascotState, setMascotState] = useState<MascotState>("idle");
  const [welcomeCopy, setWelcomeCopy] = useState(() => getWelcomeCopy("idle"));
  const [mascotVariant, setMascotVariant] = useState<MascotVariant | null>(null);
  const previousVariants = useRef<Partial<Record<"thinking" | "acting", MascotVariant>>>({});
  const [connectionMessage, setConnectionMessage] = useState("Connessione al motore…");
  const nextId = useRef(2);
  const messagesRef = useRef<HTMLDivElement>(null);
  const conversationLoadedRef = useRef(false);
  const readOnlyRef = useRef(readOnly);
  const approvalsRef = useRef<Approval[]>(approvals);
  const decidedRef = useRef<Set<string>>(new Set());

  useEffect(() => { readOnlyRef.current = readOnly; }, [readOnly]);
  useEffect(() => { approvalsRef.current = approvals; }, [approvals]);

  const addMessage = (message: NewMessage) => {
    const nextMessage: Message = { ...message, id: nextId.current++ };
    setMessages((current) => [...current, nextMessage]);
  };

  const appendServerMessages = (incoming: ConversationMessage[]) => {
    if (!incoming.length) return;
    setMessages((current) => {
      const next = [...current];
      const indexes = new Map<string, number>();
      next.forEach((message, index) => indexes.set(String(message.id), index));
      for (const raw of incoming) {
        const mapped = mapServerMessage(raw);
        const key = String(mapped.id);
        const existing = indexes.get(key);
        if (existing !== undefined) {
          next[existing] = mapped;
        } else {
          indexes.set(key, next.length);
          next.push(mapped);
        }
      }
      return next;
    });
  };

  const loadConversationSnapshot = async () => {
    try {
      const snapshot = await desktopApi.get_conversation();
      if (!snapshot?.ok) return;
      const mapped = Array.isArray(snapshot.messages)
        ? snapshot.messages.map(mapServerMessage)
        : [];
      setMessages(mapped.length ? mapped : [greeting]);
      setBusy(Boolean(snapshot.busy));
      if (snapshot.mascot_settings) setMascotSettings(snapshot.mascot_settings);
      if (snapshot.voice) setVoice(snapshot.voice);
      if (snapshot.state) {
        const allowed: MascotState[] = ["idle", "thinking", "acting", "success", "error"];
        if (allowed.includes(snapshot.state as MascotState)) {
          setStateWithVariant(snapshot.state as MascotState);
        }
      }
      if (snapshot.approval) {
        const approval: Approval = {
          id: snapshot.approval.id ?? "",
          command: snapshot.approval.command ?? "",
          reason: snapshot.approval.reason ?? "",
          risk: snapshot.approval.risk ?? "CAUTION",
          reasons: snapshot.approval.reasons ?? [],
          kind: snapshot.approval.kind ?? "shell",
        };
        setApprovals((current) =>
          current.some((item) => item.id === approval.id)
            ? current
            : [...current, approval],
        );
      } else {
        setApprovals([]);
      }
      setPendingContinue(snapshot.continue ?? null);
      setContinueSending(false);
      continueSendingRef.current = false;
      setReadOnly(false);
      readOnlyRef.current = false;
      setActiveConversationId(crypto.randomUUID());
    } catch {
      // Keep the current view if the snapshot cannot be loaded yet.
    }
  };

  const setStateWithVariant = (state: MascotState) => {
    setMascotState(state);
    setWelcomeCopy(getWelcomeCopy(state));
    const options: Partial<Record<"thinking" | "acting", MascotVariant[]>> = {
      thinking: ["think-scan", "think-tilt", "think-pulse"],
      acting: ["act-document", "act-folder", "act-search"],
    };
    const variants = state === "thinking" || state === "acting" ? options[state] : undefined;
    if (!variants) {
      setMascotVariant(null);
      return;
    }
    const variantState = state as "thinking" | "acting";
    const previous = previousVariants.current[variantState];
    const candidates = variants.filter((candidate) => candidate !== previous);
    const selected = candidates[Math.floor(Math.random() * candidates.length)];
    previousVariants.current[variantState] = selected;
    setMascotVariant(selected);
  };

  useEffect(() => {
    let active = true;
    void desktopApi.set_approval_levels(initialSettings.current.approvalLevels).then((result) => {
      if (!active) return;
      if (!result.ok) {
        setConnectionMessage(result.error ?? "Impossibile applicare le impostazioni di conferma.");
        return;
      }
      void desktopApi
        .set_computer_approval_levels(initialSettings.current.computerApprovalLevels)
        .then((computerResult) => {
          if (!active) return;
          if (!computerResult.ok) {
            setConnectionMessage(
              computerResult.error ?? "Impossibile applicare le conferme di mouse e tastiera.",
            );
            return;
          }
          setSettingsReady(true);
        });
    });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!connected || personality) return;
    let active = true;
    void desktopApi
      .get_personality()
      .then((result) => {
        if (!active || !result?.ok) return;
        setPersonality(result);
      })
      .catch(() => {
        // The settings section stays in its loading state if the server is not ready yet.
      });
    return () => { active = false; };
  }, [connected, personality]);

  useEffect(() => {
    let active = true;
    let inFlight = false;
    const poll = async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const status = await desktopApi.get_status();
        if (!active) return;
        if (!connected || !status.configured) {
          setConnected(true);
          setConfigured(status.configured);
          setModel(status.model);
          setModelDraft((current) => current || status.model);
          setConnectionMessage(
            status.configured ? "Motore collegato" : "Configura la chiave API",
          );
        }
        if (status.mascot_settings) setMascotSettings(status.mascot_settings);
        if (status.voice) setVoice(status.voice);
        setBusy(status.busy);
        setConnectionError("");
        if (!conversationLoadedRef.current) {
          conversationLoadedRef.current = true;
          try {
            await desktopApi.poll_events();
          } catch {
            // Ignore stale events; the snapshot below carries the current state.
          }
          if (!active) return;
          await loadConversationSnapshot();
          if (!active) return;
        }
        const events = await desktopApi.poll_events();
        if (!active) return;
        events.forEach((event) => {
          if (event.type === "status") {
            if (
              event.status === "thinking"
              || event.status === "acting"
              || event.status === "success"
              || event.status === "idle"
            ) {
              setStateWithVariant(event.status);
            }
          } else if (event.type === "conversation_message" && event.message) {
            if (readOnlyRef.current) {
              void loadConversationSnapshot();
            } else {
              appendServerMessages([event.message]);
            }
          } else if (event.type === "conversation_reset") {
            nextId.current = 2;
            decidedRef.current.clear();
            setMessages((current) =>
              current.length <= 1 && current[0]?.id === greeting.id
                ? current
                : [greeting],
            );
            setVisibleSuggestions(pickSuggestedPrompts());
            setActiveConversationId(crypto.randomUUID());
            setReadOnly(false);
            readOnlyRef.current = false;
            setApprovals([]);
            setPendingContinue(null);
            setContinueSending(false);
            continueSendingRef.current = false;
            setOpenPanel(null);
            setStateWithVariant("idle");
          } else if (event.type === "mascot_settings" && event.settings) {
            setMascotSettings(event.settings);
          } else if (
            (event.type === "voice_state" || event.type === "voice_settings")
            && event.voice
          ) {
            setVoice(event.voice);
          } else if (event.type === "personality_settings" && event.personality) {
            setPersonality({ ok: true, ...event.personality });
          } else if (event.type === "continue_required") {
            setPendingContinue({
              id: event.id ?? "",
              text: event.text ?? "",
              step: event.step ?? null,
            });
            setContinueSending(false);
            continueSendingRef.current = false;
            setStateWithVariant("speaking");
          } else if (event.type === "continue_decided") {
            setPendingContinue((current) =>
              current && current.id === event.id ? null : current,
            );
            setContinueSending(false);
            continueSendingRef.current = false;
            if (event.accepted) setStateWithVariant("acting");
          } else if (event.type === "approval") {
            setPendingContinue(null);
            setContinueSending(false);
            continueSendingRef.current = false;
            const approval: Approval = {
              id: event.id ?? "",
              command: event.command ?? "",
              reason: event.reason ?? "",
              risk: event.risk ?? "CAUTION",
              reasons: event.reasons ?? [],
              kind: event.kind ?? "shell",
            };
            setApprovals((current) =>
              current.some((item) => item.id === approval.id)
                ? current
                : [...current, approval],
            );
            setStateWithVariant("approval");
          } else if (event.type === "approval_decided") {
            const handledHere = decidedRef.current.delete(event.id ?? "");
            const hadApproval = approvalsRef.current.some(
              (approval) => approval.id === event.id,
            );
            setApprovals((current) => current.filter((approval) => approval.id !== event.id));
            if (hadApproval && !handledHere) {
              addMessage({
                kind: "notice",
                text: event.approved
                  ? "Hai approvato il comando."
                  : "Comando rifiutato. Non è stato eseguito.",
              });
              setStateWithVariant(event.approved ? "acting" : "thinking");
            }
          } else if (event.type === "task_finished") {
            setBusy(false);
            cancellingRef.current = false;
            setCancelling(false);
            setApprovals([]);
            setPendingContinue(null);
            setContinueSending(false);
            continueSendingRef.current = false;
          }
        });
      } catch (error) {
        if (active) {
          setConnectionMessage(`Errore di comunicazione: ${String(error)}`);
          setConnectionError(String(error));
          setConnected(false);
          setStateWithVariant("error");
        }
      } finally {
        inFlight = false;
      }
    };

    const timer = window.setInterval(() => void poll(), 500);
    const presence = new EventSource("/api/presence");
    const notifyShutdown = () => {
      navigator.sendBeacon("/api/shutdown");
    };
    window.addEventListener("pagehide", notifyShutdown);
    void poll();
    return () => {
      active = false;
      window.clearInterval(timer);
      presence.close();
      window.removeEventListener("pagehide", notifyShutdown);
    };
  }, [connected]);

  useEffect(() => {
    localStorage.setItem(
      SETTINGS_KEY,
      JSON.stringify({ theme, approvalLevels, computerApprovalLevels }),
    );
  }, [theme, approvalLevels, computerApprovalLevels]);

  const loadModelCatalog = async (refresh = false) => {
    setModelCatalogLoading(true);
    try {
      const result = await desktopApi.get_models(refresh);
      setModelCatalog(result.models);
      setModelCatalogError(result.error ?? "");
      setModelCatalogStale(Boolean(result.stale));
      setModelCatalogFetchedAt(result.fetched_at ?? null);
    } catch (error) {
      setModelCatalogError(String(error));
      setModelCatalogStale(true);
    } finally {
      setModelCatalogLoading(false);
    }
  };

  useEffect(() => {
    void loadModelCatalog();
  }, []);

  useEffect(() => {
    if (messages.length <= 1 && messages[0]?.id === greeting.id) return;
    const firstUserMessage = messages.find((message) => message.kind === "user");
    const title = firstUserMessage?.kind === "user"
      ? firstUserMessage.text.slice(0, 72)
      : "Nuova conversazione";
    // Screenshots are served from a local endpoint, so only the URL is stored.
    const conversation: SavedConversation = {
      id: activeConversationId,
      title,
      updatedAt: Date.now(),
      messages,
      activitySteps: getActivitySteps(messages),
    };
    setConversations((current) => [conversation, ...current.filter((item) => item.id !== conversation.id)].slice(0, 100));
  }, [messages, activeConversationId]);

  useEffect(() => {
    try {
      localStorage.setItem(HISTORY_KEY, JSON.stringify(conversations));
    } catch {
      setConnectionMessage("Spazio locale esaurito: elimina alcune chat dalla cronologia.");
    }
  }, [conversations]);

  useEffect(() => {
    if (messagesRef.current) {
      messagesRef.current.scrollTop = messagesRef.current.scrollHeight;
    }
  }, [messages, approvals]);

  useEffect(() => {
    if (activityRef.current) {
      activityRef.current.scrollTop = activityRef.current.scrollHeight;
    }
  }, [activitySteps.length, activeConversationId, readOnly]);

  const selectConversation = (conversation: SavedConversation) => {
    setMessages(conversation.messages);
    setVisibleSuggestions(pickSuggestedPrompts());
    setActiveConversationId(conversation.id);
    setReadOnly(true);
    setOpenPanel(null);
    setApprovals([]);
    setPendingContinue(null);
  };

  const updateModel = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const nextModel = modelDraft.trim();
    if (!nextModel || busy || modelSaving || nextModel === model) return;
    setModelSaving(true);
    const result = await desktopApi.set_model(nextModel);
    setModelSaving(false);
    if (!result.ok) {
      addMessage({ kind: "error", text: result.error ?? "Impossibile aggiornare il modello." });
      return;
    }
    setModel(nextModel);
    setModelDraft(nextModel);
  };

  const updateApprovalLevel = async (level: string, checked: boolean) => {
    const next = checked
      ? [...new Set([...approvalLevels, level])]
      : approvalLevels.filter((item) => item !== level);
    const result = await desktopApi.set_approval_levels(next);
    if (!result.ok) {
      addMessage({ kind: "error", text: result.error ?? "Impossibile aggiornare le conferme." });
      return;
    }
    setApprovalLevels(next);
  };

  const updateComputerApprovalLevel = async (level: string, checked: boolean) => {
    const next = checked
      ? [...new Set([...computerApprovalLevels, level])]
      : computerApprovalLevels.filter((item) => item !== level);
    const result = await desktopApi.set_computer_approval_levels(next);
    if (!result.ok) {
      addMessage({
        kind: "error",
        text: result.error ?? "Impossibile aggiornare le conferme di mouse e tastiera.",
      });
      return;
    }
    setComputerApprovalLevels(next);
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const prompt = draft.trim();
    if (!prompt || busy || readOnly) return;
    setDraft("");
    setBusy(true);
    setStateWithVariant("thinking");
    const result = await desktopApi.start_task(prompt);
    if (!result.ok) {
      addMessage({ kind: "error", text: result.error ?? "Impossibile avviare la richiesta." });
      setBusy(false);
      setStateWithVariant("error");
      return;
    }
    if (result.message) appendServerMessages([result.message]);
  };

  const cancelTask = async () => {
    if (!busy || cancelling) return;
    cancellingRef.current = true;
    setCancelling(true);
    const result = await desktopApi.cancel_task();
    if (!result.ok) {
      cancellingRef.current = false;
      setCancelling(false);
      addMessage({ kind: "error", text: result.error ?? "Impossibile fermare l'attività." });
    }
  };

  const decide = async (approval: Approval, approved: boolean) => {
    const result = await desktopApi.respond_to_approval(approval.id, approved);
    if (!result.ok) {
      addMessage({
        kind: "error",
        text: result?.error ?? "Non è stato possibile inviare la decisione.",
      });
      return;
    }
    decidedRef.current.add(approval.id);
    setApprovals((current) => current.filter((item) => item.id !== approval.id));
    addMessage({
      kind: "notice",
      text: approved ? "Hai approvato il comando." : "Comando rifiutato. Non è stato eseguito.",
    });
    setStateWithVariant(approved ? "acting" : "thinking");
  };

  const continueNext = async (pending: ContinueRequest) => {
    if (continueSendingRef.current) return;
    continueSendingRef.current = true;
    setContinueSending(true);
    const result = await desktopApi.respond_to_continue(pending.id);
    if (!result.ok) {
      continueSendingRef.current = false;
      setContinueSending(false);
      addMessage({
        kind: "error",
        text: result?.error ?? "Non è stato possibile inviare Avanti.",
      });
      return;
    }
    setPendingContinue((current) =>
      current && current.id === pending.id ? null : current,
    );
    continueSendingRef.current = false;
    setContinueSending(false);
    setStateWithVariant("acting");
  };

  const resetConversation = async () => {
    if (busy) return;
    const result = await desktopApi.new_conversation();
    if (!result.ok) {
      addMessage({ kind: "error", text: result?.error ?? "Impossibile iniziare una nuova chat." });
      return;
    }
    nextId.current = 2;
    setMessages([greeting]);
    setVisibleSuggestions(pickSuggestedPrompts());
    setActiveConversationId(crypto.randomUUID());
    setReadOnly(false);
    readOnlyRef.current = false;
    setApprovals([]);
    setPendingContinue(null);
    setContinueSending(false);
    continueSendingRef.current = false;
    setOpenPanel(null);
    setStateWithVariant("idle");
  };

  const updateMascotSetting = async (key: keyof MascotSettings, checked: boolean) => {
    let next: MascotSettings = { ...mascotSettings, [key]: checked };
    if (key === "autonomous" && checked) next.interactive = true;
    if (key === "interactive" && !checked) next.autonomous = false;
    setMascotSaving(true);
    const result = await desktopApi.set_mascot_settings(next);
    setMascotSaving(false);
    if (!result.ok) {
      addMessage({
        kind: "error",
        text: result.error ?? "Impossibile aggiornare le impostazioni della mascotte.",
      });
      return;
    }
    if (result.settings) setMascotSettings(result.settings);
  };

  const savePersonalityChange = async (
    next: { selected: string; custom: CustomPersonality[] },
    successMessage: string,
  ): Promise<boolean> => {
    setPersonalitySaving(true);
    setPersonalityError("");
    setPersonalityNotice("");
    const result = await desktopApi.set_personality(next);
    setPersonalitySaving(false);
    if (!result.ok) {
      setPersonalityError(result.error ?? "Impossibile salvare la personalità.");
      return false;
    }
    if (result.selected && result.custom && result.presets && result.limits) {
      setPersonality({
        ok: true,
        selected: result.selected,
        custom: result.custom,
        presets: result.presets,
        limits: result.limits,
      });
    }
    setPersonalityNotice(successMessage);
    return true;
  };

  const selectPersonality = async (id: string) => {
    if (!personality || id === personality.selected || personalitySaving) return;
    await savePersonalityChange(
      { selected: id, custom: personality.custom },
      "Personalità aggiornata.",
    );
  };

  const openAddPersonality = () => {
    setPersonalityDeleteId(null);
    setPersonalityError("");
    setPersonalityNotice("");
    setPersonalityFormError("");
    setPersonalityForm({ mode: "add", name: "", instructions: "", stepByStep: false });
  };

  const openEditPersonality = (profile: CustomPersonality) => {
    setPersonalityDeleteId(null);
    setPersonalityError("");
    setPersonalityNotice("");
    setPersonalityFormError("");
    setPersonalityForm({
      mode: "edit",
      id: profile.id,
      name: profile.name,
      instructions: profile.instructions,
      stepByStep: Boolean(profile.step_by_step),
    });
  };

  const submitPersonalityForm = async (event: FormEvent) => {
    event.preventDefault();
    if (!personality || !personalityForm || personalitySaving) return;
    const name = personalityForm.name.trim();
    const instructions = personalityForm.instructions.trim();
    if (!name) {
      setPersonalityFormError("Il nome della personalità è obbligatorio.");
      return;
    }
    if (!instructions) {
      setPersonalityFormError("Le istruzioni della personalità sono obbligatorie.");
      return;
    }
    if (
      personalityForm.mode === "add"
      && personality.custom.length >= personality.limits.max_custom
    ) {
      setPersonalityFormError(
        `Puoi creare al massimo ${personality.limits.max_custom} personalità personalizzate.`,
      );
      return;
    }
    setPersonalityFormError("");
    const custom: CustomPersonality[] = personalityForm.mode === "add"
      ? [
          ...personality.custom,
          {
            id: crypto.randomUUID(),
            name,
            instructions,
            step_by_step: personalityForm.stepByStep,
          },
        ]
      : personality.custom.map((profile) =>
          profile.id === personalityForm.id
            ? { ...profile, name, instructions, step_by_step: personalityForm.stepByStep }
            : profile,
        );
    const ok = await savePersonalityChange(
      { selected: personality.selected, custom },
      personalityForm.mode === "add" ? "Personalità aggiunta." : "Personalità aggiornata.",
    );
    if (ok) setPersonalityForm(null);
  };

  const confirmDeletePersonality = async (id: string) => {
    if (!personality || personalitySaving) return;
    const custom = personality.custom.filter((profile) => profile.id !== id);
    const selected = personality.selected === id ? "default" : personality.selected;
    const ok = await savePersonalityChange(
      { selected, custom },
      "Personalità eliminata.",
    );
    if (ok) {
      setPersonalityDeleteId(null);
      if (personalityForm?.mode === "edit" && personalityForm.id === id) {
        setPersonalityForm(null);
      }
    }
  };

  const updateVoiceSetting = async (enabled: boolean) => {
    if (voiceSaving) return;
    setVoiceSaving(true);
    setVoiceError("");
    setVoiceNotice("");
    const result = await desktopApi.set_voice_enabled(enabled);
    setVoiceSaving(false);
    if (!result.ok) {
      setVoiceError(result.error ?? "Impossibile salvare l'impostazione della voce.");
      return;
    }
    if (result.voice) {
      setVoice(result.voice);
    } else {
      setVoice((current) => (current ? { ...current, enabled } : current));
    }
    setVoiceNotice(
      enabled ? "Lettura ad alta voce attivata." : "Lettura ad alta voce disattivata.",
    );
  };

  const skipVoice = async () => {
    if (voiceSkipping) return;
    setVoiceSkipping(true);
    setVoiceError("");
    const result = await desktopApi.skip_voice();
    setVoiceSkipping(false);
    if (!result.ok) {
      const message = result.error ?? "Impossibile saltare la lettura.";
      setVoiceError(message);
      addMessage({ kind: "error", text: message });
      return;
    }
    if (result.voice) setVoice(result.voice);
  };

  const voiceActive = Boolean(
    voice
    && (
      voice.current
      || voice.queue.length > 0
      || voice.state === "queued"
      || voice.state === "speaking"
    ),
  );

  return (
    <main className="window" data-theme={theme}>
      <header className="titlebar">
        <span className="brand-badge">
          <img className="brand-mark" src="/winzi.svg" alt="" />
        </span>
        <span className="brand-text">
          <strong>Winzi</strong>
          <span>Assistente desktop</span>
        </span>
        <span className={`connection ${configured ? "online" : "offline"}`} role="status">
          <span className="connection-dot" />
          {connected ? connectionMessage : "Connessione al motore…"}
        </span>
      </header>

      <div className="app-body">
        <aside className="mascot-panel">
          <nav className="mascot-nav" aria-label="Navigazione Winzi">
            <button className="nav-button" type="button" onClick={() => setOpenPanel("history")} aria-label="Apri cronologia">
              <Icon name="history" /><span>Cronologia</span>
            </button>
            <button className="nav-button" type="button" onClick={() => setOpenPanel("settings")} aria-label="Apri impostazioni">
              <Icon name="settings" /><span>Impostazioni</span>
            </button>
          </nav>
          <h1 aria-live="polite">{welcomeCopy.title}</h1>
          <p className="subhead">{welcomeCopy.subtitle}</p>
          {activitySteps.length > 0 ? (
            <section className="activity-list" aria-label="Operazioni di questa chat">
              <h2>Operazioni in questa chat</h2>
              <div className="activity-scroll" ref={activityRef}>
                <ol>
                  {activitySteps.map((step) => (
                    <li key={step.id}>
                      <button
                        className={`activity-link activity-${step.status}`}
                        type="button"
                        title="Vai al passaggio nella chat"
                        onClick={() => {
                          const target = document.getElementById(`message-${step.descriptionMessageId ?? step.resultMessageId}`);
                          target?.scrollIntoView({ behavior: "smooth", block: "center" });
                          target?.focus({ preventScroll: true });
                        }}
                      >
                        <span className="activity-status" aria-hidden="true">
                          {step.status === "completed" ? "✓" : step.status === "failed" ? "!" : "–"}
                        </span>
                        <span>{step.title}</span>
                      </button>
                    </li>
                  ))}
                </ol>
              </div>
              <p className="activity-note">Seleziona un’operazione per ritrovare il relativo passaggio nella chat.</p>
            </section>
          ) : messages.length === 1 && messages[0]?.id === greeting.id ? (
            <section className="quick-start" aria-label="Idee per iniziare">
              <h2>Non sai da dove iniziare?</h2>
              <p>Scegli un esempio: lo inserirò nella casella, senza inviarlo.</p>
              <div className="suggested-prompts">
                {visibleSuggestions.map(({ title, prompt }) => (
                  <button
                    className="suggested-prompt"
                    type="button"
                    key={title}
                    disabled={!connected || !configured || !settingsReady}
                    onClick={() => {
                      setDraft(prompt);
                      document.getElementById("prompt")?.focus();
                    }}
                  >
                    <span className="prompt-glyph" aria-hidden="true"><Icon name="chevronRight" /></span>{title}
                  </button>
                ))}
              </div>
              <p className="quick-start-note">Winzi non controlla né modifica il PC da sola. Prima di inviare, puoi adattare la richiesta; i comandi proposti restano visibili e soggetti alle impostazioni di conferma.</p>
            </section>
          ) : null}
          <div className="mascot-stage" data-state={mascotState} data-variant={mascotVariant ?? undefined}>
            <Mascot state={mascotState} variant={mascotVariant} />
          </div>
          <p className="state-caption" aria-live="polite">
            {connectionError ? "Non riesco a raggiungere il motore." : stateLabels[mascotState]}
          </p>
          <p className="model-label">{model ? `Modello · ${model}` : "Assistente locale"}</p>
        </aside>

        <section className="chat-panel" aria-label="Conversazione con Winzi">
          <header className="chat-header">
            <div>
              <h2>Chat con Winzi</h2>
              <p>{approvalLevels.length === 3 ? "Winzi chiede conferma per ogni livello di rischio." : "I livelli di rischio non selezionati vengono approvati automaticamente."}</p>
            </div>
            <button className="quiet-button new-chat-button" type="button" onClick={resetConversation} disabled={busy}>
              <Icon name="plus" /><span>Nuova chat</span>
            </button>
          </header>

          {!configured && connected && (
            <div className="setup-notice" role="status">
              <strong>Configura OpenRouter per iniziare</strong>
              <span>
                Imposta <code>OPENROUTER_API_KEY</code> nelle variabili d'ambiente di Windows,
                poi chiudi e riapri l'app.
              </span>
            </div>
          )}

          <div className="messages" ref={messagesRef} aria-live="polite" aria-relevant="additions">
            {messages.map((message) => (
              <article
                className={`message ${message.kind}`}
                id={`message-${message.id}`}
                key={message.id}
                tabIndex={-1}
              >
                {message.kind === "result" ? (
                  <>
                    <div className="result-heading">
                      <strong>{message.code === 0 ? "Comando completato" : "Risultato del comando"}</strong>
                      <span className={message.code === 0 ? "exit-ok" : "exit-error"}>
                        Codice {message.code} · {message.duration.toFixed(1)} s
                      </span>
                    </div>
                    <code className="command-line">{message.command}</code>
                    {message.image && (
                      <figure className="screenshot">
                        <img src={message.image} alt="Screenshot dello schermo catturato da Winzi" />
                        {message.imagePath && (
                          <figcaption>Salvato in <code>{message.imagePath}</code></figcaption>
                        )}
                      </figure>
                    )}
                    {message.stdout && <pre>{message.stdout}</pre>}
                    {message.stderr && <pre className="stderr">{message.stderr}</pre>}
                  </>
                ) : (
                  <>
                    <span className="message-label">
                      {message.kind === "user" ? "Tu" : message.kind === "assistant" ? "Winzi" : "Nota"}
                    </span>
                    <MarkdownMessage text={message.text} />
                  </>
                )}
              </article>
            ))}

            {approvals.map((approval) => (
              <article className="approval-card" key={approval.id} aria-label="Conferma richiesta">
                <div className="approval-title">
                  <span className="approval-icon" aria-hidden="true"><Icon name="alert" /></span>
                  <div>
                    <strong>Prima di procedere, serve la tua conferma</strong>
                    <span className={`risk risk-${approval.risk.toLowerCase()}`}>
                      Rischio {approval.risk}
                    </span>
                  </div>
                </div>
                {approval.reason && <p className="approval-reason">{approval.reason}</p>}
                {approval.reasons.length > 0 && (
                  <ul className="risk-reasons">
                    {approval.reasons.map((reason) => <li key={reason}>{reason}</li>)}
                  </ul>
                )}
                <pre className="command-line">{approval.command}</pre>
                <div className="approval-actions">
                  <button className="quiet-button" type="button" onClick={() => void decide(approval, false)}>
                    Rifiuta
                  </button>
                  <button className="primary-button" type="button" onClick={() => void decide(approval, true)}>
                    Approva ed esegui
                  </button>
                </div>
              </article>
            ))}
            {pendingContinue && (
              <article className="approval-card continue-card" key={pendingContinue.id} aria-label="Passo passo: Avanti">
                <div className="approval-title">
                  <span className="approval-icon" aria-hidden="true"><Icon name="chevronRight" /></span>
                  <div>
                    <strong>Passo pronto</strong>
                    <span>Leggi la spiegazione, poi premi Avanti per proseguire.</span>
                  </div>
                </div>
                {pendingContinue.text && <p className="approval-reason">{pendingContinue.text}</p>}
                <div className="approval-actions">
                  <button
                    className="primary-button"
                    type="button"
                    onClick={() => void continueNext(pendingContinue)}
                    disabled={continueSending}
                  >
                    {continueSending ? "Invio…" : "Avanti"}
                  </button>
                </div>
              </article>
            )}
            {busy && approvals.length === 0 && !pendingContinue && (
              <div className="working-indicator" role="status">
                <span className="spinner" />
                {mascotState === "acting" ? "Operazione in corso…" : "Sto preparando una risposta…"}
              </div>
            )}
          </div>

          {voiceActive && (
            <div className="voice-bar" role="status" aria-live="polite">
              <span className="voice-bar-text">
                <span className="voice-dot" aria-hidden="true" />
                {voice?.current?.state === "speaking"
                  ? "Winzi sta leggendo ad alta voce"
                  : "Lettura ad alta voce in coda"}
                {voice && voice.queue_length > 0 ? ` · ${voice.queue_length} in coda` : ""}
              </span>
              <button
                className="quiet-button voice-skip-button"
                type="button"
                onClick={() => void skipVoice()}
                disabled={voiceSkipping}
              >
                {voiceSkipping ? "Salto…" : "Salta lettura"}
              </button>
            </div>
          )}
          {readOnly && <p className="readonly-notice">Stai consultando una chat archiviata. Avvia una nuova chat per continuare.</p>}
          <form className="composer" onSubmit={(event) => void submit(event)}>
            <label className="sr-only" htmlFor="prompt">Scrivi una richiesta</label>
            <input
              id="prompt"
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              placeholder="Scrivi una richiesta…"
              autoComplete="off"
              disabled={busy || readOnly || !settingsReady || !connected || !configured}
            />
            {busy ? (
              <button className="quiet-button stop-button" type="button" onClick={() => void cancelTask()} disabled={cancelling}>
                <Icon name="stop" /><span>{cancelling ? "Interruzione…" : "Stop"}</span>
              </button>
            ) : (
              <button className="primary-button send-button" type="submit" disabled={readOnly || !settingsReady || !draft.trim() || !configured}>
                <Icon name="send" /><span>Invia</span>
              </button>
            )}
          </form>
          <footer className="chat-footer">
            Verifica sempre i comandi proposti: la classificazione del rischio non è una sandbox.
            {approvalLevels.length < 3 && " I livelli non selezionati possono eseguire comandi senza conferma."}
          </footer>
        </section>
      </div>

      {openPanel && (
        <div className="panel-backdrop" role="presentation" onMouseDown={(event) => {
          if (event.target === event.currentTarget) setOpenPanel(null);
        }}>
          <section className="utility-panel" role="dialog" aria-modal="true" aria-labelledby="utility-title">
            <header className="utility-header">
              <div>
                <p>Winzi</p>
                <h2 id="utility-title">{openPanel === "history" ? "Cronologia" : "Impostazioni"}</h2>
              </div>
              <button className="quiet-button icon-button" type="button" onClick={() => setOpenPanel(null)} aria-label="Chiudi"><Icon name="close" /></button>
            </header>
            {openPanel === "history" ? (
              <div className="history-list">
                <p className="panel-hint">Le conversazioni restano salvate su questo dispositivo.</p>
                {conversations.length === 0 ? <p className="empty-history">Le tue chat appariranno qui.</p> : conversations.map((conversation) => (
                  <button className="history-item" type="button" key={conversation.id} onClick={() => selectConversation(conversation)}>
                    <strong>{conversation.title}</strong>
                    <span>{new Date(conversation.updatedAt).toLocaleString("it-IT")}</span>
                  </button>
                ))}
                {conversations.length > 0 && <button className="clear-history" type="button" onClick={() => {
                  if (window.confirm("Eliminare tutta la cronologia salvata su questo dispositivo?")) {
                    setConversations([]);
                    setMessages([greeting]);
                    setActiveConversationId(crypto.randomUUID());
                    setReadOnly(false);
                  }
                }}>Elimina cronologia</button>}
              </div>
            ) : (
              <div className="settings-content">
                <section className="settings-group mascot-settings">
                  <h3>Mascotte</h3>
                  <p>La mascotte flottante compare quando Winzi è ridotta a icona.</p>
                  <label className="approval-option">
                    <input
                      type="checkbox"
                      checked={mascotSettings.interactive}
                      onChange={(event) => void updateMascotSetting("interactive", event.target.checked)}
                      disabled={mascotSaving}
                    />
                    <span><strong>Abilita mascotte interattiva</strong><small>Chat, stop e doppio clic sulla mascotte</small></span>
                  </label>
                  <label className="approval-option">
                    <input
                      type="checkbox"
                      checked={mascotSettings.autonomous}
                      onChange={(event) => void updateMascotSetting("autonomous", event.target.checked)}
                      disabled={mascotSaving}
                    />
                    <span><strong>Usa la mascotte come interfaccia principale</strong><small>Modalità autonoma: la finestra principale parte ridotta a icona</small></span>
                  </label>
                  <label className="approval-option">
                    <input
                      type="checkbox"
                      checked={mascotSettings.show_chat}
                      onChange={(event) => void updateMascotSetting("show_chat", event.target.checked)}
                      disabled={mascotSaving}
                    />
                    <span><strong>Mostra la chat direttamente dalla mascotte</strong><small>Un clic sulla mascotte apre la chat compatta</small></span>
                  </label>
                  <label className="approval-option">
                    <input
                      type="checkbox"
                      checked={mascotSettings.always_on_top}
                      onChange={(event) => void updateMascotSetting("always_on_top", event.target.checked)}
                      disabled={mascotSaving}
                    />
                    <span><strong>Mantieni la mascotte sempre in primo piano</strong><small>Resta sopra le altre finestre mentre è visibile</small></span>
                  </label>
                </section>
                <section className="settings-group voice-settings" aria-labelledby="voice-heading">
                  <h3 id="voice-heading">Voce</h3>
                  <p>
                    Winzi può leggere ad alta voce i messaggi che mostra nei fumetti,
                    usando le voci di Windows: gratis, senza account e senza connessione.
                    Legge solo i testi destinati a te, mai comandi, output o ragionamenti.
                  </p>
                  <label className="approval-option">
                    <input
                      type="checkbox"
                      checked={Boolean(voice?.enabled)}
                      onChange={(event) => void updateVoiceSetting(event.target.checked)}
                      disabled={voiceSaving || !voice}
                    />
                    <span>
                      <strong>Leggi ad alta voce i fumetti</strong>
                      <small>Messaggi, note ed errori; disattivata di default</small>
                    </span>
                  </label>
                  {voice && !voice.available && (
                    <p className="warning-notice" role="status">
                      {voice.engine_error || "La lettura vocale è disponibile solo su Windows 10/11 con una voce installata."}
                    </p>
                  )}
                  {voiceSaving && (
                    <p className="panel-hint" role="status">Salvataggio dell'impostazione voce…</p>
                  )}
                  {voiceError && <p className="personality-error" role="alert">{voiceError}</p>}
                  {voiceNotice && !voiceError && (
                    <p className="personality-notice" role="status">{voiceNotice}</p>
                  )}
                  {voice?.last_error && (
                    <p className="warning-notice" role="status">
                      Ultimo errore voce: {voice.last_error}
                    </p>
                  )}
                </section>
                <section className="settings-group">
                  <h3>Aspetto</h3>
                  <button className="quiet-button" type="button" onClick={() => setTheme((current) => current === "light" ? "dark" : "light")}>
                    {theme === "light" ? "Passa al tema scuro" : "Passa al tema chiaro"}
                  </button>
                </section>
                <section className="settings-group">
                  <h3>Motore</h3>
                  <p>Stato: {connected ? (configured ? "Collegato" : "Chiave API non configurata") : "Non collegato"}</p>
                  <p>La chiave API si configura nelle variabili d'ambiente di Windows e non viene letta né mostrata qui.</p>
                  <form className="model-settings" onSubmit={(event) => void updateModel(event)}>
                    <ModelSelector
                      models={modelCatalog}
                      loading={modelCatalogLoading}
                      error={modelCatalogError}
                      stale={modelCatalogStale}
                      fetchedAt={modelCatalogFetchedAt}
                      value={modelDraft}
                      disabled={busy || modelSaving}
                      onSelect={(nextModel) => setModelDraft(nextModel)}
                      onManualChange={(nextModel) => setModelDraft(nextModel)}
                      onRefresh={() => void loadModelCatalog(true)}
                    />
                    <button className="quiet-button" type="submit" disabled={busy || modelSaving || !modelDraft.trim() || modelDraft.trim() === model}>
                      {modelSaving ? "Salvataggio…" : "Salva modello"}
                    </button>
                    <small>Il modello scelto dal catalogo OpenRouter resta salvato su questo dispositivo fino a una nuova modifica.</small>
                  </form>
                </section>
                <section className="settings-group personality-settings" aria-labelledby="personality-heading">
                  <h3 id="personality-heading">Personalità</h3>
                  <p>
                    Scegli come Winzi ti parla. La personalità cambia tono e lingua dei
                    messaggi: regole di sicurezza, richieste di conferma e formato delle
                    risposte restano invariati. La modalità tutor passo passo aggiunge il
                    pulsante Avanti dopo ogni spiegazione.
                  </p>
                  {busy && (
                    <p className="panel-hint">Attendi la fine dell'attività per cambiare personalità.</p>
                  )}
                  {personalityError && <p className="personality-error" role="alert">{personalityError}</p>}
                  {personalityNotice && !personalityError && (
                    <p className="personality-notice" role="status">{personalityNotice}</p>
                  )}
                  <fieldset className="personality-list" disabled={busy || personalitySaving || !settingsReady}>
                    <legend className="sr-only">Personalità preimpostate</legend>
                    {personality ? personality.presets.map((preset) => {
                      const active = personality.selected === preset.id;
                      return (
                        <label className={`personality-card${active ? " active" : ""}`} key={preset.id}>
                          <input
                            type="radio"
                            name="winzi-personality"
                            value={preset.id}
                            checked={active}
                            onChange={() => void selectPersonality(preset.id)}
                          />
                          <span className="personality-card-body">
                            <span className="personality-card-head">
                              <strong>{preset.name}</strong>
                              <span>
                                {preset.step_by_step && <span className="personality-badge">Tutor passo passo</span>}
                                {active && <span className="personality-badge">Attiva</span>}
                              </span>
                            </span>
                            <small>{preset.description}</small>
                          </span>
                        </label>
                      );
                    }) : (
                      <p className="panel-hint">Caricamento delle personalità…</p>
                    )}
                  </fieldset>
                  {personality && (
                    <>
                      <div className="personality-custom-header">
                        <h4>Personalizzate</h4>
                        <button
                          className="quiet-button"
                          type="button"
                          onClick={openAddPersonality}
                          disabled={
                            busy
                            || personalitySaving
                            || !settingsReady
                            || personalityForm !== null
                            || personality.custom.length >= personality.limits.max_custom
                          }
                        >
                          Aggiungi personalità
                        </button>
                      </div>
                      {personality.custom.length === 0 ? (
                        <p className="panel-hint">Non hai ancora creato personalità personalizzate.</p>
                      ) : (
                        <ul className="personality-custom-list">
                          {personality.custom.map((profile) => {
                            const active = personality.selected === profile.id;
                            const editingThis =
                              personalityForm !== null
                              && personalityForm.mode === "edit"
                              && personalityForm.id === profile.id;
                            return (
                              <li className={`personality-custom-item${active ? " active" : ""}`} key={profile.id}>
                                <label className="personality-custom-select">
                                  <input
                                    type="radio"
                                    name="winzi-personality"
                                    value={profile.id}
                                    checked={active}
                                    disabled={busy || personalitySaving || !settingsReady}
                                    onChange={() => void selectPersonality(profile.id)}
                                  />
                                  <span className="personality-card-body">
                                    <span className="personality-card-head">
                                      <strong>{profile.name}</strong>
                                      <span>
                                        {profile.step_by_step && <span className="personality-badge">Tutor passo passo</span>}
                                        {active && <span className="personality-badge">Attiva</span>}
                                      </span>
                                    </span>
                                    <small>{profile.instructions}</small>
                                  </span>
                                </label>
                                <div className="personality-custom-actions">
                                  <button
                                    className="link-button"
                                    type="button"
                                    onClick={() => openEditPersonality(profile)}
                                    disabled={busy || personalitySaving || !settingsReady || editingThis}
                                  >
                                    Modifica
                                  </button>
                                  <button
                                    className="link-button personality-delete"
                                    type="button"
                                    onClick={() => {
                                      setPersonalityDeleteId(profile.id);
                                      setPersonalityForm(null);
                                      setPersonalityFormError("");
                                    }}
                                    disabled={busy || personalitySaving || !settingsReady}
                                  >
                                    Elimina
                                  </button>
                                </div>
                                {personalityDeleteId === profile.id && (
                                  <div
                                    className="personality-confirm"
                                    role="group"
                                    aria-label={`Conferma eliminazione di ${profile.name}`}
                                  >
                                    <span>
                                      Eliminare «{profile.name}»?
                                      {active ? " La selezione tornerà a Predefinita." : ""}
                                    </span>
                                    <div className="personality-confirm-actions">
                                      <button
                                        className="quiet-button"
                                        type="button"
                                        onClick={() => setPersonalityDeleteId(null)}
                                        disabled={personalitySaving}
                                      >
                                        Annulla
                                      </button>
                                      <button
                                        className="primary-button personality-confirm-delete"
                                        type="button"
                                        onClick={() => void confirmDeletePersonality(profile.id)}
                                        disabled={personalitySaving || busy}
                                      >
                                        {personalitySaving ? "Eliminazione…" : "Conferma eliminazione"}
                                      </button>
                                    </div>
                                  </div>
                                )}
                              </li>
                            );
                          })}
                        </ul>
                      )}
                      {personalityForm && (
                        <form className="personality-form" onSubmit={(event) => void submitPersonalityForm(event)}>
                          <h4>{personalityForm.mode === "add" ? "Nuova personalità" : "Modifica personalità"}</h4>
                          <label htmlFor="personality-name">Nome</label>
                          <input
                            id="personality-name"
                            type="text"
                            value={personalityForm.name}
                            maxLength={personality.limits.name_max_length}
                            onChange={(event) => setPersonalityForm({ ...personalityForm, name: event.target.value })}
                            placeholder="Per esempio: Coach motivazionale"
                            autoComplete="off"
                            disabled={personalitySaving}
                          />
                          <small>
                            {personalityForm.name.trim().length}/{personality.limits.name_max_length} caratteri
                          </small>
                          <label htmlFor="personality-instructions">Istruzioni di stile</label>
                          <textarea
                            id="personality-instructions"
                            value={personalityForm.instructions}
                            maxLength={personality.limits.instructions_max_length}
                            rows={5}
                            onChange={(event) => setPersonalityForm({ ...personalityForm, instructions: event.target.value })}
                            placeholder="Descrivi come Winzi deve parlarti: tono, lingua, livello di dettaglio…"
                            disabled={personalitySaving}
                          />
                          <small>
                            {personalityForm.instructions.trim().length}/{personality.limits.instructions_max_length} caratteri
                          </small>
                          <label className="personality-check" htmlFor="personality-step-by-step">
                            <input
                              id="personality-step-by-step"
                              type="checkbox"
                              checked={personalityForm.stepByStep}
                              onChange={(event) => setPersonalityForm({
                                ...personalityForm,
                                stepByStep: event.target.checked,
                              })}
                              disabled={personalitySaving}
                            />
                            <span>
                              <strong>Tutor passo passo</strong>
                              <small>Dopo ogni spiegazione mostra Avanti e attende un clic prima di proseguire.</small>
                            </span>
                          </label>
                          {personalityFormError && (
                            <p className="personality-error" role="alert">{personalityFormError}</p>
                          )}
                          <div className="personality-form-actions">
                            <button
                              className="quiet-button"
                              type="button"
                              onClick={() => {
                                setPersonalityForm(null);
                                setPersonalityFormError("");
                              }}
                              disabled={personalitySaving}
                            >
                              Annulla
                            </button>
                            <button
                              className="primary-button"
                              type="submit"
                              disabled={
                                personalitySaving
                                || !personalityForm.name.trim()
                                || !personalityForm.instructions.trim()
                              }
                            >
                              {personalitySaving ? "Salvataggio…" : "Salva"}
                            </button>
                          </div>
                        </form>
                      )}
                      {personalitySaving && (
                        <p className="panel-hint" role="status">Salvataggio della personalità…</p>
                      )}
                    </>
                  )}
                </section>
                <section className="settings-group approval-settings">
                  <h3>Richiedi approvazione per i comandi</h3>
                  {(["SAFE", "CAUTION", "DANGEROUS"] as const).map((level) => (
                    <label className="approval-option" key={level}>
                      <input type="checkbox" checked={approvalLevels.includes(level)} onChange={(event) => void updateApprovalLevel(level, event.target.checked)}                       disabled={busy || !settingsReady} />
                      <span><strong>{level === "SAFE" ? "Sicuro" : level === "CAUTION" ? "Attenzione" : "Pericoloso"}</strong><small>{level}</small></span>
                    </label>
                  ))}
                  {approvalLevels.length > 0 && !approvalLevels.includes("DANGEROUS") && <p className="danger-notice" role="alert">I comandi classificati come pericolosi verranno eseguiti senza chiedere conferma.</p>}
                  {approvalLevels.length === 0 && <p className="danger-notice" role="alert">Nessuna conferma: Winzi eseguirà automaticamente tutti i comandi.</p>}
                  {approvalLevels.length > 0 && approvalLevels.length < 3 && approvalLevels.includes("DANGEROUS") && <p className="warning-notice">I livelli non selezionati verranno eseguiti senza chiedere conferma.</p>}
                </section>
                <section className="settings-group approval-settings">
                  <h3>Richiedi approvazione per mouse, tastiera e schermo</h3>
                  <p className="panel-hint">
                    Winzi può leggere lo schermo con uno screenshot e controllare mouse e
                    tastiera. Queste conferme sono separate da quelle dei comandi.
                  </p>
                  {(["SAFE", "CAUTION", "DANGEROUS"] as const).map((level) => (
                    <label className="approval-option" key={`computer-${level}`}>
                      <input
                        type="checkbox"
                        checked={computerApprovalLevels.includes(level)}
                        onChange={(event) => void updateComputerApprovalLevel(level, event.target.checked)}
                        disabled={busy || !settingsReady}
                      />
                      <span>
                        <strong>{level === "SAFE" ? "Sicuro" : level === "CAUTION" ? "Attenzione" : "Pericoloso"}</strong>
                        <small>{level}</small>
                      </span>
                    </label>
                  ))}
                  {computerApprovalLevels.length > 0 && !computerApprovalLevels.includes("DANGEROUS") && (
                    <p className="danger-notice" role="alert">
                      Le azioni pericolose (per esempio Alt+F4 o Win+L) verranno eseguite senza chiedere conferma.
                    </p>
                  )}
                  {computerApprovalLevels.length === 0 && (
                    <p className="danger-notice" role="alert">
                      Nessuna conferma: Winzi potrà muovere il mouse, digitare e leggere lo schermo senza chiedere.
                    </p>
                  )}
                  {computerApprovalLevels.length > 0 && computerApprovalLevels.length < 3 && computerApprovalLevels.includes("DANGEROUS") && (
                    <p className="warning-notice">
                      I livelli non selezionati verranno eseguiti senza chiedere conferma.
                    </p>
                  )}
                </section>
              </div>
            )}
          </section>
        </div>
      )}
    </main>
  );
}

export default App;
