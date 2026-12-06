import { FormEvent, useCallback, useEffect, useState } from "react";
import {
  Building2,
  Clock,
  ExternalLink,
  Globe,
  Phone,
  RefreshCw,
  Stethoscope,
} from "lucide-react";
import { fetchClinicInfo, retrieveOlostepKnowledge } from "../services/api";
import type { ClinicInfoResponse, OlostepKnowledgeResult } from "../types/integrations";

export function ClinicInfoPanel() {
  const [info, setInfo] = useState<ClinicInfoResponse | null>(null);
  const [knowledge, setKnowledge] = useState<OlostepKnowledgeResult | null>(null);
  const [queryOrUrl, setQueryOrUrl] = useState("");
  const [forceRefresh, setForceRefresh] = useState(false);
  const [loading, setLoading] = useState(true);
  const [fetchingOlostep, setFetchingOlostep] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadInfo = useCallback(() => {
    setLoading(true);
    setError(null);
    fetchClinicInfo()
      .then((res) => {
        setInfo(res);
        setKnowledge(res.source_knowledge);
      })
      .catch((err) => setError(err instanceof Error ? err.message : "Failed to load clinic info"))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    loadInfo();
  }, [loadInfo]);

  const handleRetrieve = async (e: FormEvent) => {
    e.preventDefault();
    setFetchingOlostep(true);
    setError(null);
    try {
      const trimmed = queryOrUrl.trim();
      const isUrl = trimmed.startsWith("http://") || trimmed.startsWith("https://");
      const res = await retrieveOlostepKnowledge({
        url: isUrl ? trimmed : undefined,
        query: isUrl ? undefined : trimmed || info?.clinic.name,
        force_refresh: forceRefresh,
      });
      setKnowledge(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Olostep retrieval failed.");
    } finally {
      setFetchingOlostep(false);
    }
  };

  if (loading) {
    return (
      <div className="rounded-2xl border border-[#E6E1D8] bg-white p-8 space-y-3" role="status">
        <div className="h-5 w-48 rounded bg-slate-200 animate-pulse motion-reduce:animate-none" />
        <div className="h-4 w-72 rounded bg-slate-100 animate-pulse motion-reduce:animate-none" />
        <p className="text-xs text-slate-600">Loading verified clinic information...</p>
      </div>
    );
  }

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
      {/* Verified Clinic Profile & Doctors */}
      <div className="lg:col-span-5 space-y-5">
        <div className="rounded-2xl border border-[#E6E1D8] bg-white p-6 space-y-4">
          <div className="flex items-start gap-2.5">
            <Building2 className="h-5 w-5 text-orange-600 shrink-0 mt-0.5" />
            <div>
              <h2 className="text-base font-bold text-slate-900">
                {info?.clinic.name ?? "Clinic Profile"}
              </h2>
              <p className="text-xs text-slate-600 mt-0.5">{info?.clinic.address}</p>
            </div>
          </div>

          <div className="space-y-2.5 text-xs text-slate-700 pt-2 border-t border-[#E6E1D8]">
            <p className="flex items-center gap-2">
              <Clock className="h-4 w-4 text-teal-700 shrink-0" />
              <span>{info?.clinic.hours_summary}</span>
            </p>
            <p className="flex items-center gap-2">
              <Phone className="h-4 w-4 text-teal-700 shrink-0" />
              <span>
                {info?.clinic.phone} · Standard OPD Fee: ₹{info?.clinic.consultation_fee_inr}
              </span>
            </p>
          </div>

          <div className="rounded-xl bg-[#FAF8F5] border border-[#E6E1D8] p-3 text-xs text-slate-700">
            <p className="font-semibold text-slate-900">Verified Clinic Services</p>
            <p className="mt-1 leading-relaxed">{info?.clinic.services}</p>
          </div>
        </div>

        <div className="rounded-2xl border border-[#E6E1D8] bg-white p-6 space-y-3">
          <div className="flex items-center gap-2 text-sm font-bold text-slate-900">
            <Stethoscope className="h-4 w-4 text-orange-600" />
            Active Doctors Roster
          </div>
          {info?.doctors.length ? (
            <div className="space-y-2.5">
              {info.doctors.map((doc) => (
                <div
                  key={doc.id}
                  className="rounded-xl border border-[#E6E1D8] p-3.5 text-xs space-y-1"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-bold text-slate-900 text-sm">{doc.name}</span>
                    <span className="font-mono font-semibold text-teal-800">
                      ₹{doc.consultation_fee_inr}
                    </span>
                  </div>
                  <p className="text-slate-700">
                    {doc.specialty} · {doc.languages}
                  </p>
                  <p className="text-slate-600">
                    {doc.available_days} ({doc.morning_hours} &amp; {doc.evening_hours})
                  </p>
                </div>
              ))}
            </div>
          ) : (
            <p className="text-xs text-slate-600">No active doctors found.</p>
          )}
        </div>
      </div>

      {/* Olostep Source-Backed Website Intelligence */}
      <div className="lg:col-span-7 rounded-2xl border border-[#E6E1D8] bg-white p-6 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-2 pb-4 border-b border-[#E6E1D8]">
          <div className="flex items-center gap-2">
            <Globe className="h-4 w-4 text-orange-600" />
            <div>
              <h2 className="text-sm font-bold text-slate-900">
                Source-Backed Clinic Website Extraction (Olostep)
              </h2>
              <p className="text-xs text-slate-600">
                Extracts services, doctors, opening hours &amp; appointment policies with local caching
              </p>
            </div>
          </div>
          <span
            className={`rounded-full px-2.5 py-1 text-xs font-semibold ${
              info?.olostep_configured
                ? "bg-teal-50 text-teal-900 border border-teal-200"
                : "bg-orange-50 text-orange-900 border border-orange-200"
            }`}
          >
            {info?.olostep_configured ? "Olostep Key Configured" : "Demo Cache Mode"}
          </span>
        </div>

        <form onSubmit={handleRetrieve} className="space-y-3">
          <div className="flex flex-col sm:flex-row gap-2">
            <label htmlFor="olostep-query-input" className="sr-only">
              Clinic website URL or search query
            </label>
            <input
              id="olostep-query-input"
              type="text"
              value={queryOrUrl}
              onChange={(e) => setQueryOrUrl(e.target.value)}
              placeholder="Enter clinic website URL (https://...) or clinic search query"
              className="flex-1 min-h-[44px] rounded-xl border border-slate-300 px-3.5 py-2 text-base sm:text-sm text-slate-900 placeholder:text-slate-500"
            />
            <button
              type="submit"
              disabled={fetchingOlostep}
              className="inline-flex min-h-[44px] items-center justify-center gap-1.5 rounded-xl bg-orange-600 px-4 py-2 text-sm font-semibold text-white hover:bg-orange-700 disabled:opacity-50"
            >
              <RefreshCw className={`h-4 w-4 ${fetchingOlostep ? "animate-spin" : ""}`} />
              {fetchingOlostep ? "Fetching..." : "Fetch & Cache"}
            </button>
          </div>
          <label className="inline-flex items-center gap-2 text-xs text-slate-700">
            <input
              type="checkbox"
              checked={forceRefresh}
              onChange={(e) => setForceRefresh(e.target.checked)}
              className="h-4 w-4 rounded border-slate-300 text-orange-600"
            />
            Refresh cache (calls live Olostep API when configured)
          </label>
        </form>

        {error && (
          <div
            role="alert"
            className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-900 flex items-center justify-between gap-2"
          >
            <span>{error}</span>
            <button type="button" onClick={loadInfo} className="font-semibold underline">
              Retry
            </button>
          </div>
        )}

        {knowledge ? (
          <div className="rounded-xl border border-[#E6E1D8] bg-[#FAF8F5] p-4 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex items-center gap-2">
                <span className="rounded bg-slate-900 px-2 py-0.5 font-mono text-[11px] text-white">
                  {knowledge.provider} ({knowledge.mode})
                </span>
                <span
                  className={`rounded px-2 py-0.5 font-mono text-[11px] ${
                    knowledge.cached
                      ? "bg-teal-100 text-teal-900"
                      : "bg-blue-100 text-blue-900"
                  }`}
                >
                  {knowledge.cached ? "Cache Hit" : "Fresh Retrieval"}
                </span>
              </div>
              <span className="font-mono text-[11px] text-slate-600">
                Retrieved: {new Date(knowledge.retrieved_at).toLocaleString()}
              </span>
            </div>

            {knowledge.note && (
              <p className="text-xs text-slate-700">{knowledge.note}</p>
            )}

            {knowledge.error && (
              <p className="rounded-lg border border-rose-200 bg-rose-50 p-2.5 text-xs text-rose-900">
                {knowledge.error}
              </p>
            )}

            <div className="text-xs">
              <span className="font-semibold text-slate-800">Source URL: </span>
              {knowledge.source_url.startsWith("http") ? (
                <a
                  href={knowledge.source_url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 font-mono text-orange-700 hover:underline break-all"
                >
                  {knowledge.source_url}
                  <ExternalLink className="h-3 w-3 shrink-0" />
                </a>
              ) : (
                <code className="font-mono text-slate-800 break-all">
                  {knowledge.source_url || "—"}
                </code>
              )}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
              <div className="rounded-lg bg-white border border-[#E6E1D8] p-3">
                <p className="font-semibold text-slate-900 mb-1.5">Extracted Services</p>
                {knowledge.services.length > 0 ? (
                  <ul className="list-disc pl-4 space-y-1 text-slate-700">
                    {knowledge.services.map((s) => (
                      <li key={s}>{s}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-slate-500">No service lines extracted.</p>
                )}
              </div>
              <div className="rounded-lg bg-white border border-[#E6E1D8] p-3">
                <p className="font-semibold text-slate-900 mb-1.5">Extracted Doctors</p>
                {knowledge.doctors.length > 0 ? (
                  <ul className="list-disc pl-4 space-y-1 text-slate-700">
                    {knowledge.doctors.map((d) => (
                      <li key={d}>{d}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-slate-500">No doctor lines extracted from source.</p>
                )}
              </div>
            </div>

            <div className="rounded-lg bg-white border border-[#E6E1D8] p-3 text-xs space-y-2">
              <div>
                <span className="font-semibold text-slate-900">Opening Hours: </span>
                <span className="text-slate-700">{knowledge.opening_hours || "—"}</span>
              </div>
              <div>
                <span className="font-semibold text-slate-900">Appointment Policies: </span>
                <span className="text-slate-700">{knowledge.appointment_policies || "—"}</span>
              </div>
            </div>
          </div>
        ) : (
          <div className="rounded-xl border border-dashed border-[#E6E1D8] p-6 text-center text-xs text-slate-600">
            Click <strong>Fetch &amp; Cache</strong> to retrieve and store source-backed clinic
            information.
          </div>
        )}
      </div>
    </div>
  );
}
