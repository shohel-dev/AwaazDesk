import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  CalendarClock,
  CheckCircle2,
  History,
  RefreshCw,
  ShieldAlert,
  Ticket,
  Volume2,
  X,
} from "lucide-react";
import {
  cancelAppointmentWithConfirm,
  confirmAppointmentBooking,
  fetchAppointmentAuditLogs,
  fetchAppointmentAvailability,
  fetchAppointments,
  prepareAppointmentBooking,
  rescheduleAppointmentWithConfirm,
} from "../services/api";
import {
  getSpeechSynthesisTuning,
  prepareSpeechChunks,
  selectTtsVoice,
} from "../utils/voiceSupport";
import type {
  AppointmentAuditLogItem,
  AppointmentItem,
  AvailabilityOverviewResponse,
  DoctorAvailabilityItem,
  PreparedBookingResponse,
} from "../types/integrations";

const VISIT_TYPES = [
  "OPD Consultation",
  "Follow-up Visit",
  "Pediatric Checkup",
  "Routine Health Check",
] as const;

export function AppointmentsPanel({
  onDatabaseChanged,
}: {
  onDatabaseChanged: () => void;
}) {
  const [appointments, setAppointments] = useState<AppointmentItem[]>([]);
  const [availability, setAvailability] =
    useState<AvailabilityOverviewResponse | null>(null);
  const [auditLogs, setAuditLogs] = useState<AppointmentAuditLogItem[]>([]);
  const [selectedDate, setSelectedDate] = useState<string>("");
  const [selectedDoctor, setSelectedDoctor] =
    useState<DoctorAvailabilityItem | null>(null);
  const [selectedSlot, setSelectedSlot] = useState<string>("");

  const [patientName, setPatientName] = useState("");
  const [patientPhone, setPatientPhone] = useState("");
  const [visitType, setVisitType] = useState<(typeof VISIT_TYPES)[number]>(
    "OPD Consultation"
  );

  const [prepared, setPrepared] = useState<PreparedBookingResponse | null>(null);
  const [confirmIdempotencyKey, setConfirmIdempotencyKey] = useState<string>("");
  const [bookedBanner, setBookedBanner] = useState<{
    id: number;
    token: string;
    summary: string;
  } | null>(null);

  const [rescheduleTarget, setRescheduleTarget] = useState<AppointmentItem | null>(
    null
  );
  const [rescheduleDate, setRescheduleDate] = useState<string>("");
  const [rescheduleSlot, setRescheduleSlot] = useState<string>("");
  const [rescheduleSlots, setRescheduleSlots] = useState<string[]>([]);

  const [cancelTarget, setCancelTarget] = useState<AppointmentItem | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const submittingRef = useRef(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadAll = useCallback(async (targetDate?: string) => {
    setLoading(true);
    try {
      const [apptsRes, availRes, auditRes] = await Promise.all([
        fetchAppointments(),
        fetchAppointmentAvailability(targetDate || undefined),
        fetchAppointmentAuditLogs(),
      ]);
      setAppointments(apptsRes.appointments);
      setAvailability(availRes);
      setAuditLogs(auditRes.logs);
      setSelectedDate(availRes.selected_date);
      if (availRes.doctors.length > 0) {
        setSelectedDoctor((prev) => {
          const match = prev
            ? availRes.doctors.find((d) => d.id === prev.id)
            : undefined;
          return match ?? availRes.doctors[0];
        });
      }
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : "Failed to load appointment data."
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleDateChange = (nextDate: string) => {
    setSelectedDate(nextDate);
    setSelectedSlot("");
    setPrepared(null);
    void loadAll(nextDate);
  };

  const handlePrepare = async (e: FormEvent) => {
    e.preventDefault();
    if (!selectedDoctor || !selectedSlot) {
      setErrorMsg("Please select an available doctor and open time slot first.");
      return;
    }
    setSubmitting(true);
    setErrorMsg(null);
    setBookedBanner(null);
    try {
      const prep = await prepareAppointmentBooking({
        doctor_id: selectedDoctor.id,
        appointment_date: selectedDate,
        time_slot: selectedSlot,
        patient_name: patientName,
        patient_phone: patientPhone,
        visit_type: visitType,
      });
      setPrepared(prep);
      setConfirmIdempotencyKey(
        `desk-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`
      );
    } catch (err) {
      setPrepared(null);
      setErrorMsg(
        err instanceof Error ? err.message : "Unable to validate booking details."
      );
    } finally {
      setSubmitting(false);
    }
  };

  const handleConfirmBooking = async () => {
    if (!prepared || submittingRef.current) return;
    submittingRef.current = true;
    setSubmitting(true);
    setErrorMsg(null);
    try {
      const confirmed = await confirmAppointmentBooking({
        doctor_id: prepared.doctor_id,
        appointment_date: prepared.appointment_date,
        time_slot: prepared.time_slot,
        patient_name: prepared.patient_name,
        patient_phone: prepared.patient_phone,
        visit_type: prepared.visit_type,
        confirmed_by_patient: true,
        idempotency_key: confirmIdempotencyKey || undefined,
      });
      setBookedBanner({
        id: confirmed.id,
        token: confirmed.token_number,
        summary: `${confirmed.patient_name} with ${confirmed.doctor_name} on ${confirmed.appointment_date} at ${confirmed.time_slot}`,
      });
      setPrepared(null);
      setConfirmIdempotencyKey("");
      setSelectedSlot("");
      setPatientName("");
      setPatientPhone("");
      await loadAll(selectedDate);
      onDatabaseChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Booking confirmation failed.");
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  };

  const openReschedule = async (appt: AppointmentItem) => {
    setCancelTarget(null);
    setRescheduleTarget(appt);
    setRescheduleDate(appt.appointment_date);
    setRescheduleSlot("");
    setErrorMsg(null);
    try {
      const avail = await fetchAppointmentAvailability(
        appt.appointment_date,
        appt.doctor_id
      );
      setRescheduleSlots(avail.doctors[0]?.available_slots ?? []);
    } catch (err) {
      setRescheduleSlots([]);
      setErrorMsg(
        err instanceof Error ? err.message : "Could not load open slots for rescheduling."
      );
    }
  };

  const handleRescheduleDateChange = async (newDate: string) => {
    if (!rescheduleTarget) return;
    setRescheduleDate(newDate);
    setRescheduleSlot("");
    try {
      const avail = await fetchAppointmentAvailability(
        newDate,
        rescheduleTarget.doctor_id
      );
      setRescheduleSlots(avail.doctors[0]?.available_slots ?? []);
    } catch (err) {
      setRescheduleSlots([]);
      setErrorMsg(
        err instanceof Error ? err.message : "Could not load open slots for that date."
      );
    }
  };

  const handleConfirmReschedule = async () => {
    if (!rescheduleTarget || !rescheduleSlot) return;
    setSubmitting(true);
    setErrorMsg(null);
    try {
      await rescheduleAppointmentWithConfirm(rescheduleTarget.id, {
        new_date: rescheduleDate,
        new_time_slot: rescheduleSlot,
        confirmed_by_patient: true,
      });
      setRescheduleTarget(null);
      await loadAll(selectedDate);
      onDatabaseChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Reschedule failed.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleConfirmCancel = async () => {
    if (!cancelTarget) return;
    setSubmitting(true);
    setErrorMsg(null);
    try {
      await cancelAppointmentWithConfirm(cancelTarget.id, {
        confirmed_by_patient: true,
        reason: "Cancelled via desk after patient confirmation",
      });
      setCancelTarget(null);
      await loadAll(selectedDate);
      onDatabaseChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Cancellation failed.");
    } finally {
      setSubmitting(false);
    }
  };

  const speakReadback = (text: string) => {
    if (typeof window === "undefined" || !("speechSynthesis" in window)) return;
    window.speechSynthesis.cancel();
    const liveVoices = window.speechSynthesis.getVoices();
    const selection = selectTtsVoice(liveVoices, "English", text);
    const chunks = prepareSpeechChunks(text, "English");
    const matchedVoice = selection.voice
      ? liveVoices.find(
          (v) => v.name === selection.voice?.name && v.lang === selection.voice?.lang
        )
      : undefined;
    const tuning = getSpeechSynthesisTuning(matchedVoice?.lang ?? "en-IN");

    chunks.forEach((chunk) => {
      const utter = new SpeechSynthesisUtterance(chunk);
      if (matchedVoice) {
        utter.voice = matchedVoice;
        utter.lang = matchedVoice.lang;
      } else {
        utter.lang = "en-IN";
      }
      utter.rate = tuning.rate;
      utter.pitch = tuning.pitch;
      window.speechSynthesis.speak(utter);
    });
  };

  return (
    <div className="space-y-6">
      {/* Safety Banner */}
      <div className="rounded-xl border border-[#E6E1D8] bg-white px-4 py-3 text-xs text-slate-700 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldAlert className="h-4 w-4 text-orange-600 shrink-0" />
          <span>
            <strong>Synthetic Patients Only:</strong> Collects name, phone, and general visit
            type only — never unnecessary medical history. For emergencies, call{" "}
            <strong>108 / 112</strong>.
          </span>
        </div>
        <button
          type="button"
          onClick={() => void loadAll(selectedDate)}
          className="inline-flex min-h-[36px] items-center gap-1 rounded-lg border border-[#E6E1D8] px-3 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh Slots
        </button>
      </div>

      {errorMsg && (
        <div
          role="alert"
          className="rounded-xl border border-rose-200 bg-rose-50 p-3.5 text-xs text-rose-900 flex items-center justify-between gap-3"
        >
          <span>{errorMsg}</span>
          <button
            type="button"
            onClick={() => setErrorMsg(null)}
            className="min-h-[32px] px-2 font-semibold text-rose-800 hover:underline"
          >
            Dismiss
          </button>
        </div>
      )}

      {bookedBanner && (
        <div className="rounded-xl border-2 border-dashed border-teal-300 bg-teal-50/70 p-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 text-xs text-teal-950">
            <CheckCircle2 className="h-5 w-5 text-teal-700 shrink-0" />
            <div>
              <p className="font-bold">Appointment Confirmed (#{bookedBanner.id})</p>
              <p className="text-teal-900">{bookedBanner.summary}</p>
            </div>
          </div>
          <span className="inline-flex items-center gap-1.5 rounded-lg bg-teal-800 px-3 py-1.5 font-mono text-xs font-bold text-white">
            <Ticket className="h-3.5 w-3.5" />
            Token {bookedBanner.token}
          </span>
        </div>
      )}

      {/* Booking Wizard: Live SQLite Availability + Read-Back Confirmation */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        <div className="lg:col-span-7 rounded-2xl border border-[#E6E1D8] bg-white p-5 space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-bold text-slate-900">
              1. Choose Doctor, Date &amp; Open Slot
            </h2>
            <span className="text-xs text-slate-600 font-mono">{selectedDate}</span>
          </div>

          {loading && !availability ? (
            <div className="py-8 text-center text-xs text-slate-600" role="status">
              Checking doctor schedule and available slots...
            </div>
          ) : (
            <>
              {/* Date Tabs */}
              <div className="flex flex-wrap gap-1.5" role="group" aria-label="Select date">
                {availability?.upcoming_dates.map((d) => (
                  <button
                    key={d.date}
                    type="button"
                    aria-pressed={selectedDate === d.date}
                    onClick={() => handleDateChange(d.date)}
                    className={`min-h-[40px] rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${
                      selectedDate === d.date
                        ? "border-orange-600 bg-orange-50 text-orange-900 font-semibold"
                        : "border-[#E6E1D8] bg-white text-slate-700 hover:bg-[#FAF8F5]"
                    }`}
                  >
                    {d.label}
                  </button>
                ))}
              </div>

              {/* Semantic Doctor Selector Buttons + Slot Grid */}
              <div className="space-y-3">
                {availability?.doctors.map((doc) => {
                  const isSelectedDoc = selectedDoctor?.id === doc.id;
                  return (
                    <div
                      key={doc.id}
                      className={`rounded-xl border p-4 transition-colors ${
                        isSelectedDoc
                          ? "border-orange-300 bg-orange-50/30 ring-1 ring-orange-200"
                          : "border-[#E6E1D8] bg-white"
                      }`}
                    >
                      <button
                        type="button"
                        aria-pressed={isSelectedDoc}
                        onClick={() => {
                          setSelectedDoctor(doc);
                          setSelectedSlot("");
                          setPrepared(null);
                        }}
                        className="w-full flex flex-wrap items-center justify-between gap-2 text-left"
                      >
                        <div>
                          <p className="text-sm font-bold text-slate-900">{doc.name}</p>
                          <p className="text-xs text-slate-600">
                            {doc.specialty} · {doc.available_days} · ₹{doc.consultation_fee_inr}
                          </p>
                        </div>
                        <span className="font-mono text-xs rounded bg-[#FAF8F5] border border-[#E6E1D8] px-2.5 py-1 text-slate-700">
                          {doc.works_on_date
                            ? `${doc.available_slots.length} slots open`
                            : "Off on this date"}
                        </span>
                      </button>

                      {isSelectedDoc && doc.works_on_date && (
                        doc.available_slots.length > 0 ? (
                          <div className="mt-3 pt-3 border-t border-[#E6E1D8] flex flex-wrap gap-2">
                            {doc.available_slots.map((slot) => (
                              <button
                                key={slot}
                                type="button"
                                aria-pressed={selectedSlot === slot}
                                onClick={() => {
                                  setSelectedSlot(slot);
                                  setPrepared(null);
                                }}
                                className={`min-h-[44px] rounded-lg border px-3 py-1.5 font-mono text-xs transition-colors ${
                                  selectedSlot === slot
                                    ? "border-orange-600 bg-orange-600 text-white font-semibold"
                                    : "border-[#E6E1D8] bg-white text-slate-800 hover:border-orange-400"
                                }`}
                              >
                                {slot}
                              </button>
                            ))}
                          </div>
                        ) : (
                          <p className="mt-3 text-xs text-slate-600">
                            No open slots remain for {doc.name} on {selectedDate}.
                          </p>
                        )
                      )}
                    </div>
                  );
                })}
              </div>
            </>
          )}
        </div>

        {/* Step 2 & 3: Patient Info + Read-back + Explicit Confirmation */}
        <div className="lg:col-span-5 rounded-2xl border border-[#E6E1D8] bg-white p-5 space-y-4">
          <h2 className="text-sm font-bold text-slate-900">
            2. Patient Details &amp; Read-Back Confirmation
          </h2>

          <form onSubmit={handlePrepare} className="space-y-3 text-xs">
            <div className="rounded-xl bg-[#FAF8F5] border border-[#E6E1D8] p-3">
              <span className="text-slate-600">Selected slot: </span>
              <strong className="text-slate-900">
                {selectedDoctor ? selectedDoctor.name : "—"} · {selectedDate || "—"} ·{" "}
                {selectedSlot || "Pick an open slot"}
              </strong>
            </div>

            <div>
              <label
                htmlFor="patient-name-input"
                className="block font-semibold text-slate-800 mb-1"
              >
                Synthetic Patient Name
              </label>
              <input
                id="patient-name-input"
                type="text"
                required
                value={patientName}
                onChange={(e) => setPatientName(e.target.value)}
                placeholder="e.g. Kiran Kulkarni"
                className="w-full min-h-[44px] rounded-xl border border-slate-300 px-3 py-2 text-base sm:text-sm text-slate-900"
              />
            </div>

            <div>
              <label
                htmlFor="patient-phone-input"
                className="block font-semibold text-slate-800 mb-1"
              >
                10-Digit Phone Number
              </label>
              <input
                id="patient-phone-input"
                type="tel"
                required
                value={patientPhone}
                onChange={(e) => setPatientPhone(e.target.value)}
                placeholder="e.g. 9000001234"
                className="w-full min-h-[44px] rounded-xl border border-slate-300 px-3 py-2 text-base sm:text-sm font-mono text-slate-900"
              />
            </div>

            <div>
              <label
                htmlFor="visit-type-select"
                className="block font-semibold text-slate-800 mb-1"
              >
                Visit Type (Non-Clinical)
              </label>
              <select
                id="visit-type-select"
                value={visitType}
                onChange={(e) =>
                  setVisitType(e.target.value as (typeof VISIT_TYPES)[number])
                }
                className="w-full min-h-[44px] rounded-xl border border-slate-300 px-3 py-2 text-base sm:text-sm text-slate-900 bg-white"
              >
                {VISIT_TYPES.map((vt) => (
                  <option key={vt} value={vt}>
                    {vt}
                  </option>
                ))}
              </select>
            </div>

            <button
              type="submit"
              disabled={submitting || !selectedSlot}
              className="w-full min-h-[44px] rounded-xl bg-slate-900 px-4 py-2.5 text-sm font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
            >
              Review &amp; Read Back Details
            </button>
          </form>

          {prepared && (
            <div className="rounded-xl border border-orange-300 bg-orange-50 p-4 space-y-3">
              <div className="flex items-start justify-between gap-2">
                <p className="text-xs font-bold text-orange-950">
                  3. Confirm Appointment Details
                </p>
                <button
                  type="button"
                  onClick={() => speakReadback(prepared.readback_summary)}
                  className="inline-flex min-h-[32px] items-center gap-1 text-xs font-semibold text-orange-800 hover:underline"
                >
                  <Volume2 className="h-3.5 w-3.5" />
                  Read Aloud
                </button>
              </div>
              <p className="text-xs text-slate-900 leading-relaxed">
                {prepared.readback_summary}
              </p>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  disabled={submitting}
                  onClick={() => void handleConfirmBooking()}
                  className="flex-1 min-h-[44px] rounded-lg bg-orange-600 px-3 py-2 text-xs font-semibold text-white hover:bg-orange-700 disabled:opacity-50"
                >
                  Confirm Booking &amp; Issue Token
                </button>
                <button
                  type="button"
                  onClick={() => setPrepared(null)}
                  className="min-h-[44px] rounded-lg border border-slate-300 bg-white px-4 py-2 text-xs font-semibold text-slate-700"
                >
                  Edit
                </button>
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Inline Reschedule / Cancel Confirmation Prompts */}
      {rescheduleTarget && (
        <div className="rounded-2xl border border-orange-300 bg-orange-50 p-5 space-y-3">
          <div className="flex items-center justify-between">
            <p className="text-xs font-bold text-orange-950">
              Confirm Reschedule — Appointment #{rescheduleTarget.id} (
              {rescheduleTarget.patient_name})
            </p>
            <button
              type="button"
              onClick={() => setRescheduleTarget(null)}
              className="text-xs font-semibold text-slate-700 hover:underline"
            >
              Close
            </button>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <label htmlFor="reschedule-date-select" className="sr-only">
              New date
            </label>
            <select
              id="reschedule-date-select"
              value={rescheduleDate}
              onChange={(e) => void handleRescheduleDateChange(e.target.value)}
              className="min-h-[44px] rounded-lg border border-slate-300 bg-white px-3 py-1.5"
            >
              {availability?.upcoming_dates.map((d) => (
                <option key={d.date} value={d.date}>
                  {d.label} ({d.date})
                </option>
              ))}
            </select>
            <label htmlFor="reschedule-slot-select" className="sr-only">
              New time slot
            </label>
            <select
              id="reschedule-slot-select"
              value={rescheduleSlot}
              onChange={(e) => setRescheduleSlot(e.target.value)}
              className="min-h-[44px] rounded-lg border border-slate-300 bg-white px-3 py-1.5 font-mono"
            >
              <option value="">Select open slot...</option>
              {rescheduleSlots.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
            <button
              type="button"
              disabled={!rescheduleSlot || submitting}
              onClick={() => void handleConfirmReschedule()}
              className="min-h-[44px] rounded-lg bg-orange-600 px-4 py-1.5 font-semibold text-white hover:bg-orange-700 disabled:opacity-50"
            >
              Confirm Reschedule
            </button>
          </div>
        </div>
      )}

      {cancelTarget && (
        <div className="rounded-2xl border border-rose-300 bg-rose-50 p-5 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 text-xs text-rose-950">
            <AlertTriangle className="h-5 w-5 text-rose-700 shrink-0" />
            <span>
              Confirm cancellation of Appointment <strong>#{cancelTarget.id}</strong> for{" "}
              <strong>{cancelTarget.patient_name}</strong> ({cancelTarget.appointment_date} at{" "}
              {cancelTarget.time_slot})?
            </span>
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              disabled={submitting}
              onClick={() => void handleConfirmCancel()}
              className="min-h-[44px] rounded-lg bg-rose-700 px-4 py-1.5 text-xs font-semibold text-white hover:bg-rose-800"
            >
              Confirm Cancellation
            </button>
            <button
              type="button"
              onClick={() => setCancelTarget(null)}
              className="min-h-[44px] rounded-lg border border-slate-300 bg-white px-4 py-1.5 text-xs font-semibold text-slate-700"
            >
              Keep Appointment
            </button>
          </div>
        </div>
      )}

      {/* Scheduled Appointments (Responsive Cards on Mobile + Table on Desktop) */}
      <div className="rounded-2xl border border-[#E6E1D8] bg-white overflow-hidden">
        <div className="px-5 sm:px-6 py-4 border-b border-[#E6E1D8] flex items-center gap-2">
          <CalendarClock className="h-4 w-4 text-orange-600" />
          <h2 className="text-sm font-bold text-slate-900">
            Scheduled Appointments ({appointments.length})
          </h2>
        </div>

        {appointments.length === 0 ? (
          <div className="p-8 text-center text-xs text-slate-600">
            No appointments scheduled yet. Select a doctor and open slot above to book one.
          </div>
        ) : (
          <>
            {/* Mobile Card List */}
            <div className="md:hidden divide-y divide-[#E6E1D8]">
              {appointments.map((appt) => (
                <div key={appt.id} className="p-4 space-y-2.5 text-xs">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <p className="font-bold text-slate-900 text-sm">{appt.patient_name}</p>
                      <p className="font-mono text-slate-600">{appt.patient_phone}</p>
                    </div>
                    <span
                      className={`rounded-full px-2.5 py-0.5 font-semibold ${
                        appt.status === "confirmed"
                          ? "bg-teal-50 text-teal-900"
                          : appt.status === "cancelled"
                            ? "bg-rose-50 text-rose-900"
                            : appt.status === "completed"
                              ? "bg-slate-100 text-slate-700"
                              : "bg-amber-50 text-amber-900"
                      }`}
                    >
                      {appt.status}
                    </span>
                  </div>
                  <p className="text-slate-700">
                    {appt.doctor_name} ·{" "}
                    <span className="font-mono">
                      {appt.appointment_date} {appt.time_slot}
                    </span>
                    {appt.token_number ? ` · Token ${appt.token_number}` : ""}
                  </p>
                  {(appt.status === "confirmed" ||
                    appt.status === "pending_confirmation") && (
                    <div className="flex gap-2 pt-1">
                      <button
                        type="button"
                        onClick={() => void openReschedule(appt)}
                        className="min-h-[40px] flex-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 font-semibold text-slate-800"
                      >
                        Reschedule
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setRescheduleTarget(null);
                          setCancelTarget(appt);
                        }}
                        className="min-h-[40px] flex-1 rounded-lg border border-rose-200 bg-rose-50 px-3 py-1.5 font-semibold text-rose-800"
                      >
                        Cancel
                      </button>
                    </div>
                  )}
                </div>
              ))}
            </div>

            {/* Desktop Table */}
            <div className="hidden md:block overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="bg-[#FAF8F5] text-slate-700 font-semibold border-b border-[#E6E1D8]">
                  <tr>
                    <th className="px-5 py-3">Patient</th>
                    <th className="px-5 py-3">Doctor</th>
                    <th className="px-5 py-3">Date &amp; Slot</th>
                    <th className="px-5 py-3">Token</th>
                    <th className="px-5 py-3">Status</th>
                    <th className="px-5 py-3">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#E6E1D8]">
                  {appointments.map((appt) => (
                    <tr key={appt.id} className="hover:bg-[#FAF8F5]/70">
                      <td className="px-5 py-3.5">
                        <p className="font-semibold text-slate-900">{appt.patient_name}</p>
                        <p className="font-mono text-[11px] text-slate-600">
                          {appt.patient_phone} · {appt.reason}
                        </p>
                      </td>
                      <td className="px-5 py-3.5 text-slate-700">{appt.doctor_name}</td>
                      <td className="px-5 py-3.5 font-mono text-slate-800">
                        {appt.appointment_date} · {appt.time_slot}
                      </td>
                      <td className="px-5 py-3.5 font-mono font-semibold text-orange-700">
                        {appt.token_number ?? "—"}
                      </td>
                      <td className="px-5 py-3.5">
                        <span
                          className={`rounded-full px-2.5 py-0.5 font-semibold ${
                            appt.status === "confirmed"
                              ? "bg-teal-50 text-teal-900"
                              : appt.status === "cancelled"
                                ? "bg-rose-50 text-rose-900"
                                : appt.status === "completed"
                                  ? "bg-slate-100 text-slate-700"
                                  : "bg-amber-50 text-amber-900"
                          }`}
                        >
                          {appt.status}
                        </span>
                      </td>
                      <td className="px-5 py-3.5">
                        {(appt.status === "confirmed" ||
                          appt.status === "pending_confirmation") && (
                          <div className="flex items-center gap-1.5">
                            <button
                              type="button"
                              onClick={() => void openReschedule(appt)}
                              className="min-h-[34px] rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                            >
                              Reschedule
                            </button>
                            <button
                              type="button"
                              onClick={() => {
                                setRescheduleTarget(null);
                                setCancelTarget(appt);
                              }}
                              className="inline-flex min-h-[34px] items-center gap-1 rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-1 text-xs font-semibold text-rose-800"
                            >
                              <X className="h-3 w-3" />
                              Cancel
                            </button>
                          </div>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>

      {/* Immutable Audit History */}
      <div className="rounded-2xl border border-[#E6E1D8] bg-white p-6 space-y-3">
        <div className="flex items-center gap-2">
          <History className="h-4 w-4 text-orange-600" />
          <h2 className="text-sm font-bold text-slate-900">Appointment Audit History</h2>
        </div>
        <div className="max-h-60 overflow-y-auto space-y-2">
          {auditLogs.length ? (
            auditLogs.map((log) => (
              <div
                key={log.id}
                className="rounded-xl border border-[#E6E1D8] bg-[#FAF8F5] px-3.5 py-2.5 text-xs flex flex-wrap items-center justify-between gap-2"
              >
                <div>
                  <span className="font-mono font-bold text-slate-900">{log.action}</span>
                  <span className="text-slate-600"> · by {log.actor}</span>
                  <p className="text-slate-700 mt-0.5">{log.details}</p>
                </div>
                <div className="text-right font-mono text-[11px] text-slate-600">
                  {log.token_number && (
                    <span className="block text-orange-700 font-semibold">
                      Token {log.token_number}
                    </span>
                  )}
                  <span>{new Date(log.created_at).toLocaleString()}</span>
                </div>
              </div>
            ))
          ) : (
            <p className="text-xs text-slate-600">
              No appointment audit entries recorded yet. Book, reschedule, or cancel an
              appointment to record audit logs.
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
