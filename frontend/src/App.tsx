import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  Building2,
  CalendarClock,
  CheckCircle2,
  Compass,
  ListOrdered,
  Menu,
  Mic,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  WifiOff,
  X,
} from "lucide-react";
import { AppointmentsPanel } from "./components/AppointmentsPanel";
import { ClinicDiscoveryPanel } from "./components/ClinicDiscoveryPanel";
import { ClinicInfoPanel } from "./components/ClinicInfoPanel";
import { QueueTokensPanel } from "./components/QueueTokensPanel";
import { VoiceReceptionist } from "./components/VoiceReceptionist";
import { API_BASE_URL, fetchHealth, resetDemoData } from "./services/api";
import type { HealthResponse } from "./types/health";

type NavSection = "reception" | "appointments" | "queue" | "clinic" | "discovery";

const VALID_SECTIONS: NavSection[] = [
  "reception",
  "appointments",
  "queue",
  "clinic",
  "discovery",
];

function getInitialSection(): NavSection {
  if (typeof window === "undefined") return "reception";
  const hash = window.location.hash.replace(/^#/, "") as NavSection;
  return VALID_SECTIONS.includes(hash) ? hash : "reception";
}

const NAV_ITEMS: Array<{
  id: NavSection;
  group: "desk" | "ops";
  label: string;
  description: string;
  icon: typeof Mic;
}> = [
  {
    id: "reception",
    group: "desk",
    label: "Voice Receptionist",
    description: "Speak or type in Marathi, Hindi, Hinglish, or English",
    icon: Mic,
  },
  {
    id: "appointments",
    group: "desk",
    label: "Appointments",
    description: "Doctor slots, read-back confirmation & audit log",
    icon: CalendarClock,
  },
  {
    id: "queue",
    group: "desk",
    label: "Queue & Tokens",
    description: "OPD token callboard, Cyberwave twin & escalation tasks",
    icon: ListOrdered,
  },
  {
    id: "clinic",
    group: "desk",
    label: "Clinic Information",
    description: "Verified timings, doctors & source-backed answers",
    icon: Building2,
  },
  {
    id: "discovery",
    group: "ops",
    label: "Clinic Discovery",
    description: "Regional clinic search (separate from patient records)",
    icon: Compass,
  },
];

export default function App() {
  const [activeSection, setActiveSection] = useState<NavSection>(getInitialSection);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [loadingHealth, setLoadingHealth] = useState(true);
  const [resettingDemo, setResettingDemo] = useState(false);
  const [resetEpoch, setResetEpoch] = useState(0);
  const [healthError, setHealthError] = useState<string | null>(null);

  const navigateTo = useCallback((section: NavSection) => {
    setActiveSection(section);
    setMobileMenuOpen(false);
    if (typeof window !== "undefined" && window.location.hash !== `#${section}`) {
      window.history.pushState({ section }, "", `#${section}`);
    }
  }, []);

  useEffect(() => {
    const syncFromHash = () => {
      const hash = window.location.hash.replace(/^#/, "") as NavSection;
      setActiveSection(VALID_SECTIONS.includes(hash) ? hash : "reception");
    };
    if (!window.location.hash) {
      window.history.replaceState({ section: "reception" }, "", "#reception");
    }
    window.addEventListener("hashchange", syncFromHash);
    window.addEventListener("popstate", syncFromHash);
    return () => {
      window.removeEventListener("hashchange", syncFromHash);
      window.removeEventListener("popstate", syncFromHash);
    };
  }, []);

  const loadHealth = useCallback(async () => {
    setLoadingHealth(true);
    setHealthError(null);
    try {
      const data = await fetchHealth();
      setHealth(data);
    } catch (error) {
      setHealth(null);
      setHealthError(
        error instanceof Error ? error.message : "Unable to reach AwaazDesk backend."
      );
    } finally {
      setLoadingHealth(false);
    }
  }, []);

  useEffect(() => {
    void loadHealth();
  }, [loadHealth]);

  const handleResetDemo = useCallback(async () => {
    if (resettingDemo) return;
    setResettingDemo(true);
    setHealthError(null);
    try {
      await resetDemoData();
      if (typeof window !== "undefined") {
        window.localStorage.removeItem("awaazdesk_voice_session_id");
      }
      setResetEpoch((prev) => prev + 1);
      await loadHealth();
    } catch (error) {
      setHealthError(
        error instanceof Error ? error.message : "Failed to reset demo data."
      );
    } finally {
      setResettingDemo(false);
    }
  }, [loadHealth, resettingDemo]);

  const activeNav = NAV_ITEMS.find((item) => item.id === activeSection) ?? NAV_ITEMS[0];

  return (
    <div className="min-h-screen bg-[#FAF8F5] text-slate-900 flex flex-col lg:flex-row">
      {/* Desktop Sidebar */}
      <aside className="hidden lg:flex lg:w-72 lg:flex-col lg:border-r lg:border-[#E6E1D8] lg:bg-white">
        <BrandHeader clinicName={health?.clinic_name} />

        <nav className="flex-1 px-3.5 py-4 space-y-1" aria-label="Primary Navigation">
          {NAV_ITEMS.map((item, idx) => {
            const Icon = item.icon;
            const isActive = item.id === activeSection;
            const showOpsDivider = idx > 0 && item.group === "ops" && NAV_ITEMS[idx - 1].group === "desk";
            return (
              <div key={item.id}>
                {showOpsDivider && (
                  <p className="px-3 pt-4 pb-1 text-xs font-semibold text-slate-500">
                    Operations &amp; Discovery
                  </p>
                )}
                <a
                  href={`#${item.id}`}
                  onClick={(e) => {
                    e.preventDefault();
                    navigateTo(item.id);
                  }}
                  aria-current={isActive ? "page" : undefined}
                  className={`flex items-start gap-3 rounded-xl px-3.5 py-3 text-left transition-colors ${
                    isActive
                      ? "bg-orange-50 text-slate-900 ring-1 ring-orange-200"
                      : "text-slate-700 hover:bg-[#FAF8F5]"
                  }`}
                >
                  <Icon
                    className={`mt-0.5 h-5 w-5 shrink-0 ${
                      isActive ? "text-orange-600" : "text-slate-500"
                    }`}
                  />
                  <span>
                    <span className="block text-sm font-semibold">{item.label}</span>
                    <span className="block text-xs text-slate-600 mt-0.5 leading-snug">
                      {item.description}
                    </span>
                  </span>
                </a>
              </div>
            );
          })}
        </nav>

        <div className="p-4 border-t border-[#E6E1D8]">
          <SafetyCard />
        </div>
      </aside>

      {/* Mobile Header */}
      <header className="lg:hidden sticky top-0 z-30 flex items-center justify-between border-b border-[#E6E1D8] bg-white px-4 py-2.5">
        <div className="flex items-center gap-2.5 min-w-0">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-orange-600 text-white font-bold">
            A
          </div>
          <div className="min-w-0">
            <p className="text-sm font-bold text-slate-900 leading-tight truncate">
              AwaazDesk
            </p>
            <p className="text-xs text-slate-600 leading-tight truncate">
              {health?.clinic_name ?? "Clinic Reception"}
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={() => setMobileMenuOpen((prev) => !prev)}
          className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-lg border border-[#E6E1D8] p-2 text-slate-700 hover:bg-slate-50"
          aria-label={mobileMenuOpen ? "Close navigation menu" : "Open navigation menu"}
          aria-expanded={mobileMenuOpen}
        >
          {mobileMenuOpen ? <X className="h-5 w-5" /> : <Menu className="h-5 w-5" />}
        </button>
      </header>

      {/* Mobile Navigation Drawer */}
      {mobileMenuOpen && (
        <nav
          aria-label="Mobile Navigation"
          className="lg:hidden border-b border-[#E6E1D8] bg-white px-4 py-3 space-y-1.5"
        >
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const isActive = item.id === activeSection;
            return (
              <a
                key={item.id}
                href={`#${item.id}`}
                onClick={(e) => {
                  e.preventDefault();
                  navigateTo(item.id);
                }}
                aria-current={isActive ? "page" : undefined}
                className={`flex min-h-[44px] items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium ${
                  isActive
                    ? "bg-orange-50 text-orange-800 ring-1 ring-orange-200"
                    : "text-slate-700 hover:bg-slate-50"
                }`}
              >
                <Icon className="h-4 w-4 shrink-0" />
                <span>{item.label}</span>
              </a>
            );
          })}
        </nav>
      )}

      {/* Main Content Area */}
      <div className="flex-1 flex flex-col min-w-0">
        {/* Clean Contextual Top Bar */}
        <div className="border-b border-[#E6E1D8] bg-white px-4 sm:px-8 py-3.5">
          <div className="max-w-6xl mx-auto flex flex-col gap-2.5 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <h1 className="text-lg sm:text-xl font-bold tracking-tight text-slate-900">
                {activeNav.label}
              </h1>
              <p className="text-xs sm:text-sm text-slate-600">
                {health?.clinic_name ?? "Arogya Seva Polyclinic (Demo)"} · {activeNav.description}
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {loadingHealth ? (
                <span className="inline-flex items-center gap-1.5 rounded-full border border-[#E6E1D8] bg-[#FAF8F5] px-3 py-1 text-xs font-medium text-slate-700">
                  <RefreshCw className="h-3.5 w-3.5 animate-spin text-orange-600" />
                  Connecting...
                </span>
              ) : health ? (
                <>
                  <span className="inline-flex items-center gap-1.5 rounded-full border border-teal-200 bg-teal-50 px-3 py-1 text-xs font-semibold text-teal-900">
                    <CheckCircle2 className="h-3.5 w-3.5 text-teal-700" />
                    Desk Ready
                  </span>
                  <span
                    className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-semibold ${
                      health.integrations.llm.mode === "live"
                        ? "border-blue-200 bg-blue-50 text-blue-900"
                        : "border-orange-200 bg-orange-50 text-orange-900"
                    }`}
                  >
                    <Activity className="h-3.5 w-3.5" />
                    {health.integrations.llm.mode === "live"
                      ? "Live Gemini"
                      : "Demo Mode (No API Key)"}
                  </span>
                </>
              ) : (
                <span className="inline-flex items-center gap-1.5 rounded-full border border-rose-200 bg-rose-50 px-3 py-1 text-xs font-semibold text-rose-900">
                  <WifiOff className="h-3.5 w-3.5" />
                  Server Offline
                </span>
              )}

              <button
                type="button"
                onClick={() => void handleResetDemo()}
                disabled={resettingDemo}
                className="inline-flex min-h-[36px] items-center gap-1.5 rounded-lg border border-orange-200 bg-orange-50/70 px-3 py-1 text-xs font-medium text-orange-900 hover:bg-orange-100 disabled:opacity-50 transition-colors"
                title="Reset appointments, tokens, and session state to clean synthetic demo data"
              >
                <RotateCcw className={`h-3.5 w-3.5 ${resettingDemo ? "animate-spin" : ""}`} />
                {resettingDemo ? "Resetting..." : "Reset Demo"}
              </button>

              <button
                type="button"
                onClick={() => void loadHealth()}
                className="inline-flex min-h-[36px] items-center gap-1.5 rounded-lg border border-[#E6E1D8] bg-white px-3 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 transition-colors"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                Refresh
              </button>
            </div>
          </div>
        </div>

        {/* Workspace Body */}
        <main className="flex-1 px-4 sm:px-8 py-5 sm:py-6">
          <div className="max-w-6xl mx-auto space-y-5">
            {healthError && (
              <div
                role="alert"
                className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-900 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3"
              >
                <div>
                  <p className="font-semibold">Unable to connect to AwaazDesk server</p>
                  <p className="text-xs text-rose-800 mt-0.5">
                    Target: <code className="font-mono">{API_BASE_URL}/api/health</code> —{" "}
                    {healthError}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => void loadHealth()}
                  className="self-start sm:self-auto min-h-[40px] rounded-lg bg-rose-700 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-rose-800"
                >
                  Retry Connection
                </button>
              </div>
            )}

            {/* Active Section */}
            {activeSection === "reception" && (
              <VoiceReceptionist
                key={`reception-${resetEpoch}`}
                health={health}
                onDatabaseChanged={() => void loadHealth()}
              />
            )}
            {activeSection === "appointments" && (
              <AppointmentsPanel
                key={`appointments-${resetEpoch}`}
                onDatabaseChanged={() => void loadHealth()}
              />
            )}
            {activeSection === "queue" && (
              <QueueTokensPanel
                key={`queue-${resetEpoch}`}
                onDatabaseChanged={() => void loadHealth()}
              />
            )}
            {activeSection === "clinic" && <ClinicInfoPanel />}
            {activeSection === "discovery" && <ClinicDiscoveryPanel />}

            {/* Mobile Safety Card */}
            <div className="lg:hidden">
              <SafetyCard />
            </div>

            {/* Footer Attribution */}
            <footer className="pt-2 pb-4 border-t border-[#E6E1D8] text-xs text-slate-600 flex flex-wrap items-center justify-between gap-2">
              <span>
                AwaazDesk — Multilingual Clinic Reception (Synthetic Demo Data · No Medical
                Diagnosis)
              </span>
              <span>
                Built with FastAPI, React, Tailwind CSS, SQLite · AI-assisted development disclosed
                in docs
              </span>
            </footer>
          </div>
        </main>
      </div>
    </div>
  );
}

function BrandHeader({ clinicName }: { clinicName?: string }) {
  return (
    <div className="px-5 py-5 border-b border-[#E6E1D8] flex items-center gap-3">
      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-orange-600 text-white font-bold text-lg">
        A
      </div>
      <div className="min-w-0">
        <p className="text-base font-bold tracking-tight text-slate-900">AwaazDesk</p>
        <p className="text-xs text-slate-600 truncate">
          {clinicName ?? "Voice-First Clinic Desk"}
        </p>
      </div>
    </div>
  );
}

function SafetyCard() {
  return (
    <div className="rounded-xl border border-[#E6E1D8] bg-[#FAF8F5] p-3.5 text-xs text-slate-700">
      <div className="flex items-center gap-2 font-semibold text-slate-900">
        <ShieldCheck className="h-4 w-4 text-teal-700 shrink-0" />
        Clinical Safety Boundaries
      </div>
      <p className="mt-1.5 leading-relaxed">
        Reception and scheduling only. Never diagnoses or prescribes medicines. Emergencies are
        escalated to <strong>108 / 112</strong>. Explicit confirmation required before booking.
      </p>
    </div>
  );
}
