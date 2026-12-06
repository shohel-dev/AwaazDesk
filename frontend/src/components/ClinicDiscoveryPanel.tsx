import { FormEvent, useEffect, useState } from "react";
import { Building, ExternalLink, Search, ShieldCheck, Users } from "lucide-react";
import { discoverHealthcareBusinesses } from "../services/api";
import type { CrustdataDiscoverResponse } from "../types/integrations";

export function ClinicDiscoveryPanel() {
  const [query, setQuery] = useState("outpatient clinics Pune India");
  const [domain, setDomain] = useState("");
  const [data, setData] = useState<CrustdataDiscoverResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const runSearch = async (searchQuery: string, enrichDomain: string) => {
    setLoading(true);
    setError(null);
    try {
      const res = await discoverHealthcareBusinesses({
        query: searchQuery,
        domain: enrichDomain.trim() || undefined,
        limit: 6,
      });
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Crustdata discovery failed.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void runSearch("outpatient clinics Pune India", "");
  }, []);

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    void runSearch(query, domain);
  };

  return (
    <div className="space-y-6">
      <div className="rounded-2xl border border-[#E6E1D8] bg-white p-6 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3 pb-4 border-b border-[#E6E1D8]">
          <div>
            <h2 className="text-base font-bold text-slate-900">
              Crustdata Healthcare Business Discovery
            </h2>
            <p className="text-xs text-slate-600 mt-0.5">
              Company Search &amp; Company Enrichment for regional clinic discovery
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1.5 rounded-full border border-teal-200 bg-teal-50 px-3 py-1 text-xs font-semibold text-teal-900">
              <ShieldCheck className="h-3.5 w-3.5" />
              Isolated from Patient Records · Private Contacts Omitted
            </span>
            {data && (
              <span
                className={`rounded-full px-2.5 py-1 text-xs font-semibold ${
                  data.mode === "live"
                    ? "bg-blue-50 text-blue-900 border border-blue-200"
                    : data.mode === "error"
                      ? "bg-rose-50 text-rose-900 border border-rose-200"
                      : "bg-orange-50 text-orange-900 border border-orange-200"
                }`}
              >
                {data.provider} ({data.mode})
              </span>
            )}
          </div>
        </div>

        <form onSubmit={handleSubmit} className="grid grid-cols-1 md:grid-cols-12 gap-3">
          <div className="md:col-span-6">
            <label
              htmlFor="crustdata-query-input"
              className="block text-xs font-semibold text-slate-800 mb-1"
            >
              Company Search Query
            </label>
            <input
              id="crustdata-query-input"
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="e.g. polyclinic diagnostics Mumbai"
              className="w-full min-h-[44px] rounded-xl border border-slate-300 px-3.5 py-2 text-base sm:text-sm text-slate-900"
            />
          </div>
          <div className="md:col-span-4">
            <label
              htmlFor="crustdata-domain-input"
              className="block text-xs font-semibold text-slate-800 mb-1"
            >
              Or Enrich by Domain (Optional)
            </label>
            <input
              id="crustdata-domain-input"
              type="text"
              value={domain}
              onChange={(e) => setDomain(e.target.value)}
              placeholder="e.g. apolloclinic.com"
              className="w-full min-h-[44px] rounded-xl border border-slate-300 px-3.5 py-2 text-base sm:text-sm text-slate-900"
            />
          </div>
          <div className="md:col-span-2 flex items-end">
            <button
              type="submit"
              disabled={loading}
              className="w-full min-h-[44px] inline-flex items-center justify-center gap-1.5 rounded-xl bg-orange-600 px-4 py-2 text-sm font-semibold text-white hover:bg-orange-700 disabled:opacity-50"
            >
              <Search className="h-4 w-4" />
              {loading ? "Searching..." : "Discover"}
            </button>
          </div>
        </form>

        {data?.note && <p className="text-xs text-slate-600">{data.note}</p>}
        {(error || data?.error) && (
          <div
            role="alert"
            className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-900 flex items-center justify-between gap-2"
          >
            <span>{error ?? data?.error}</span>
            <button
              type="button"
              onClick={() => void runSearch(query, domain)}
              className="font-semibold underline"
            >
              Retry
            </button>
          </div>
        )}
      </div>

      {loading ? (
        <div
          className="rounded-2xl border border-[#E6E1D8] bg-white p-8 text-center text-xs text-slate-600"
          role="status"
        >
          Searching healthcare businesses...
        </div>
      ) : data && data.results.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-[#E6E1D8] bg-white p-8 text-center text-xs text-slate-600">
          No healthcare organizations matched that search. Try a broader city or clinic keyword.
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {data?.results.map((company) => (
            <div
              key={`${company.company_name}-${company.domain}`}
              className="rounded-2xl border border-[#E6E1D8] bg-white p-5 flex flex-col justify-between space-y-4"
            >
              <div className="space-y-2">
                <div className="flex items-start gap-2">
                  <Building className="h-4 w-4 text-orange-600 shrink-0 mt-0.5" />
                  <h3 className="text-sm font-bold text-slate-900 leading-snug">
                    {company.company_name}
                  </h3>
                </div>
                <p className="text-xs text-slate-600">
                  {[company.city, company.country].filter(Boolean).join(", ")} · {company.industry}
                </p>
                <p className="text-xs text-slate-700 leading-relaxed">{company.description}</p>
                <div className="flex flex-wrap gap-1.5 pt-1">
                  {company.specialties.map((spec) => (
                    <span
                      key={spec}
                      className="rounded-full bg-[#FAF8F5] border border-[#E6E1D8] px-2.5 py-0.5 text-[11px] font-medium text-slate-700"
                    >
                      {spec}
                    </span>
                  ))}
                </div>
              </div>

              <div className="pt-3 border-t border-[#E6E1D8] flex items-center justify-between text-xs text-slate-600">
                <span className="inline-flex items-center gap-1">
                  <Users className="h-3.5 w-3.5" />
                  {company.employee_count_range} staff
                </span>
                {company.website ? (
                  <a
                    href={company.website}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 font-mono text-orange-700 hover:underline"
                  >
                    {company.domain || "website"}
                    <ExternalLink className="h-3 w-3" />
                  </a>
                ) : (
                  <span className="font-mono">{company.domain || "—"}</span>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
