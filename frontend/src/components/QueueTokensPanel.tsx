import { FormEvent, useCallback, useEffect, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  ClipboardCheck,
  Cpu,
  ListOrdered,
  Play,
  Radio,
  RefreshCw,
} from "lucide-react";
import {
  connectCyberwaveAsset,
  createHumanReviewTask,
  exploreCyberwaveCatalog,
  fetchBitsbeeStatus,
  fetchQueueTokens,
  updateHumanReviewTask,
  updateQueueTokenStatus,
} from "../services/api";
import type {
  BitsbeeStatusResponse,
  CyberwaveStatusResponse,
  QueueTokenItem,
} from "../types/integrations";

const STATUS_LABELS: Record<string, string> = {
  waiting: "Waiting",
  in_consultation: "In Consultation",
  completed: "Completed",
  skipped: "Skipped",
};

export function QueueTokensPanel({
  onDatabaseChanged,
}: {
  onDatabaseChanged: () => void;
}) {
  const [tokens, setTokens] = useState<QueueTokenItem[]>([]);
  const [cyberwave, setCyberwave] = useState<CyberwaveStatusResponse | null>(null);
  const [bitsbee, setBitsbee] = useState<BitsbeeStatusResponse | null>(null);
  const [catalogQuery, setCatalogQuery] = useState("display");
  const [catalogResult, setCatalogResult] = useState<{
    connected: boolean;
    mode: string;
    catalog_items: Array<Record<string, unknown>>;
    error?: string | null;
  } | null>(null);
  const [assetKey, setAssetKey] = useState("cyberwave/clinic-queue-display");
  const [reviewSummary, setReviewSummary] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const [queueRes, bitsbeeRes] = await Promise.all([
        fetchQueueTokens(),
        fetchBitsbeeStatus(),
      ]);
      setTokens(queueRes.tokens);
      setCyberwave(queueRes.cyberwave);
      setBitsbee(bitsbeeRes);
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : "Failed to load queue and escalation status."
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleTokenAdvance = async (
    tokenId: number,
    nextStatus: "in_consultation" | "completed" | "skipped"
  ) => {
    setBusy(true);
    setErrorMsg(null);
    try {
      await updateQueueTokenStatus(tokenId, nextStatus);
      await loadAll();
      onDatabaseChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Could not update queue token.");
    } finally {
      setBusy(false);
    }
  };

  const handleExploreCatalog = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await exploreCyberwaveCatalog(catalogQuery);
      setCatalogResult(res);
      await loadAll();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Cyberwave catalog request failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleConnectTwin = async () => {
    setBusy(true);
    setErrorMsg(null);
    try {
      await connectCyberwaveAsset({ asset_key: assetKey });
      await loadAll();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Cyberwave twin connection failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleCreateReviewTask = async (e: FormEvent) => {
    e.preventDefault();
    if (!reviewSummary.trim()) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      await createHumanReviewTask({
        patient_name: "Desk Escalation",
        reason: "Manual receptionist review",
        summary: reviewSummary.trim(),
      });
      setReviewSummary("");
      await loadAll();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Could not create human-review task.");
    } finally {
      setBusy(false);
    }
  };

  const handleTaskUpdate = async (taskId: number, status: "approved" | "resolved") => {
    setBusy(true);
    setErrorMsg(null);
    try {
      await updateHumanReviewTask(taskId, status);
      await loadAll();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Could not update review task.");
    } finally {
      setBusy(false);
    }
  };

  const activeToken = tokens.find((t) => t.status === "in_consultation");
  const waitingCount = tokens.filter((t) => t.status === "waiting").length;

  return (
    <div className="space-y-6">
      {errorMsg && (
        <div
          role="alert"
          className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-xs text-rose-900 flex items-center justify-between gap-3"
        >
          <span>{errorMsg}</span>
          <button
            type="button"
            onClick={() => void loadAll()}
            className="min-h-[36px] rounded-lg bg-rose-700 px-3 py-1 font-semibold text-white"
          >
            Retry
          </button>
        </div>
      )}

      {/* OPD "Now Serving" Bright Spot */}
      <div className="rounded-2xl border border-[#E6E1D8] bg-white p-5 flex flex-wrap items-center justify-between gap-4">
        <div>
          <p className="text-xs font-medium text-slate-600">Current OPD Callboard</p>
          <p className="mt-1 text-lg font-bold text-slate-900">
            {activeToken
              ? `Now Serving ${activeToken.token_number} — ${activeToken.doctor_name}`
              : "No patient currently in consultation"}
          </p>
        </div>
        <div className="flex items-center gap-3 text-xs">
          <span className="rounded-xl bg-orange-50 border border-orange-200 px-3 py-2 font-semibold text-orange-900">
            {waitingCount} waiting
          </span>
          <button
            type="button"
            onClick={() => void loadAll()}
            className="inline-flex min-h-[40px] items-center gap-1.5 rounded-xl border border-[#E6E1D8] px-3 py-1.5 font-medium text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      {/* Top Grid: OPD Queue Tokens + Cyberwave Digital Twin */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        <div className="lg:col-span-6 rounded-2xl border border-[#E6E1D8] bg-white p-6 space-y-4">
          <div className="flex items-center gap-2">
            <ListOrdered className="h-4 w-4 text-orange-600" />
            <h2 className="text-base font-bold text-slate-900">OPD Queue Tokens</h2>
          </div>

          {loading && tokens.length === 0 ? (
            <p className="py-6 text-center text-xs text-slate-600" role="status">
              Loading OPD queue tokens...
            </p>
          ) : tokens.length === 0 ? (
            <p className="py-6 text-center text-xs text-slate-600">
              No queue tokens issued today. Confirm an appointment to generate a token.
            </p>
          ) : (
            <div className="space-y-2.5">
              {tokens.map((tok) => (
                <div
                  key={tok.id}
                  className="rounded-xl border border-[#E6E1D8] p-3.5 flex flex-wrap items-center justify-between gap-3"
                >
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-sm font-bold text-slate-900 bg-orange-50 border border-orange-200 rounded-lg px-2.5 py-0.5">
                        {tok.token_number}
                      </span>
                      <span className="text-xs font-semibold text-slate-700">
                        {STATUS_LABELS[tok.status] ?? tok.status}
                      </span>
                    </div>
                    <p className="text-xs text-slate-600 mt-1">
                      {tok.doctor_name} · {tok.token_date}
                    </p>
                  </div>

                  <div className="flex items-center gap-1.5">
                    {tok.status === "waiting" && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void handleTokenAdvance(tok.id, "in_consultation")}
                        className="inline-flex min-h-[40px] items-center gap-1 rounded-lg bg-orange-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-orange-700 disabled:opacity-50"
                      >
                        <Play className="h-3 w-3" />
                        Call Next
                      </button>
                    )}
                    {tok.status === "in_consultation" && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void handleTokenAdvance(tok.id, "completed")}
                        className="inline-flex min-h-[40px] items-center gap-1 rounded-lg bg-teal-700 px-3 py-1.5 text-xs font-semibold text-white hover:bg-teal-800 disabled:opacity-50"
                      >
                        <CheckCircle2 className="h-3 w-3" />
                        Complete
                      </button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Cyberwave Digital Twin & Honest Status Log */}
        <div className="lg:col-span-6 rounded-2xl border border-[#E6E1D8] bg-white p-6 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 pb-3 border-b border-[#E6E1D8]">
            <div className="flex items-center gap-2">
              <Cpu className="h-4 w-4 text-orange-600" />
              <div>
                <h2 className="text-sm font-bold text-slate-900">
                  Cyberwave Queue Display Twin
                </h2>
                <p className="text-xs text-slate-600">
                  SDK: <code className="font-mono">{cyberwave?.sdk_package ?? "cyberwave"}</code>
                </p>
              </div>
            </div>
            <span
              className={`rounded-full px-2.5 py-1 text-xs font-semibold ${
                cyberwave?.configured
                  ? "bg-teal-50 text-teal-900 border border-teal-200"
                  : "bg-amber-50 text-amber-900 border border-amber-200"
              }`}
            >
              {cyberwave?.configured ? "API Key Configured" : "Unconfigured (No Fake Sync)"}
            </span>
          </div>

          <form onSubmit={handleExploreCatalog} className="flex flex-col sm:flex-row gap-2">
            <label htmlFor="cyberwave-catalog-query" className="sr-only">
              Cyberwave catalog search query
            </label>
            <input
              id="cyberwave-catalog-query"
              type="text"
              value={catalogQuery}
              onChange={(e) => setCatalogQuery(e.target.value)}
              placeholder="Explore Cyberwave catalog (e.g. display, kiosk)"
              className="flex-1 min-h-[44px] rounded-xl border border-slate-300 px-3 py-2 text-base sm:text-xs text-slate-900"
            />
            <button
              type="submit"
              disabled={busy}
              className="min-h-[44px] rounded-xl bg-slate-900 px-3.5 py-2 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
            >
              Explore Catalog
            </button>
          </form>

          <div className="flex flex-col sm:flex-row gap-2">
            <label htmlFor="cyberwave-asset-key" className="sr-only">
              Cyberwave twin asset key
            </label>
            <input
              id="cyberwave-asset-key"
              type="text"
              value={assetKey}
              onChange={(e) => setAssetKey(e.target.value)}
              placeholder="Catalog asset key"
              className="flex-1 min-h-[44px] rounded-xl border border-slate-300 px-3 py-2 text-base sm:text-xs font-mono text-slate-900"
            />
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleConnectTwin()}
              className="min-h-[44px] inline-flex items-center justify-center gap-1 rounded-xl border border-orange-300 bg-orange-50 px-3.5 py-2 text-xs font-semibold text-orange-900 hover:bg-orange-100 disabled:opacity-50"
            >
              <Radio className="h-3.5 w-3.5" />
              Connect Twin
            </button>
          </div>

          {catalogResult?.error && (
            <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
              <strong>Actual SDK Status ({catalogResult.mode}):</strong> {catalogResult.error}
            </div>
          )}

          <div>
            <p className="text-xs font-semibold text-slate-800 mb-2">
              Cyberwave Event &amp; Error Audit Log
            </p>
            <div className="max-h-56 overflow-y-auto space-y-2">
              {cyberwave?.logs.length ? (
                cyberwave.logs.map((log) => (
                  <div
                    key={log.id}
                    className="rounded-lg border border-[#E6E1D8] bg-[#FAF8F5] p-2.5 text-xs"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono font-semibold text-slate-900">
                        {log.event_type} {log.token_number ? `· ${log.token_number}` : ""}
                      </span>
                      <span
                        className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-bold ${
                          log.status === "synced"
                            ? "bg-teal-100 text-teal-900"
                            : log.status === "unconfigured"
                              ? "bg-amber-100 text-amber-900"
                              : "bg-rose-100 text-rose-900"
                        }`}
                      >
                        {log.status}
                      </span>
                    </div>
                    <p className="mt-1 text-slate-700">{log.detail}</p>
                  </div>
                ))
              ) : (
                <p className="text-xs text-slate-600">
                  Confirm an appointment or test a Cyberwave action to record real status logs.
                </p>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Bottom: Human-Review Task Workflow & Honest Bitsbee Ops Status */}
      <div className="rounded-2xl border border-[#E6E1D8] bg-white p-6 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-[#E6E1D8]">
          <div className="flex items-center gap-2">
            <ClipboardCheck className="h-4 w-4 text-orange-600" />
            <div>
              <h2 className="text-sm font-bold text-slate-900">
                Front-Desk Human Review &amp; Escalation Queue
              </h2>
              <p className="text-xs text-slate-600">{bitsbee?.mcp.note}</p>
            </div>
          </div>
          <span
            className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-semibold ${
              bitsbee?.mcp.connected
                ? "bg-teal-50 text-teal-900 border border-teal-200"
                : "bg-[#FAF8F5] text-slate-700 border border-[#E6E1D8]"
            }`}
          >
            <AlertCircle className="h-3.5 w-3.5" />
            Bitsbee MCP: {bitsbee?.mcp.status ?? "checking"}
          </span>
        </div>

        <form onSubmit={handleCreateReviewTask} className="flex flex-col sm:flex-row gap-2">
          <label htmlFor="human-review-summary" className="sr-only">
            Human-review escalation summary
          </label>
          <input
            id="human-review-summary"
            type="text"
            value={reviewSummary}
            onChange={(e) => setReviewSummary(e.target.value)}
            placeholder="Add a human-review escalation note for the clinic desk..."
            className="flex-1 min-h-[44px] rounded-xl border border-slate-300 px-3.5 py-2 text-base sm:text-sm text-slate-900"
          />
          <button
            type="submit"
            disabled={busy || !reviewSummary.trim()}
            className="min-h-[44px] rounded-xl bg-orange-600 px-4 py-2 text-xs font-semibold text-white hover:bg-orange-700 disabled:opacity-50"
          >
            Add Review Task
          </button>
        </form>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {bitsbee?.tasks.length ? (
            bitsbee.tasks.map((task) => (
              <div
                key={task.id}
                className="rounded-xl border border-[#E6E1D8] bg-[#FAF8F5] p-3.5 text-xs space-y-2"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-bold text-slate-900">
                    #{task.id} · {task.patient_name}
                  </span>
                  <span className="rounded bg-white border border-[#E6E1D8] px-2 py-0.5 font-mono text-[11px] text-slate-700">
                    {task.status}
                  </span>
                </div>
                <p className="text-slate-700">{task.summary}</p>
                {task.status === "pending_review" && (
                  <div className="flex gap-2 pt-1">
                    <button
                      type="button"
                      onClick={() => void handleTaskUpdate(task.id, "approved")}
                      className="min-h-[36px] rounded-lg bg-slate-900 px-3 py-1 text-xs font-semibold text-white"
                    >
                      Approve
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleTaskUpdate(task.id, "resolved")}
                      className="min-h-[36px] rounded-lg border border-slate-300 bg-white px-3 py-1 text-xs font-semibold text-slate-700"
                    >
                      Resolve
                    </button>
                  </div>
                )}
              </div>
            ))
          ) : (
            <p className="text-xs text-slate-600">
              No human-review tasks logged yet. Trigger a human handoff or emergency in Voice
              Receptionist, or add a note above.
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
