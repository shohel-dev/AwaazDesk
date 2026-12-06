export interface DoctorItem {
  id: number;
  name: string;
  specialty: string;
  languages: string;
  available_days: string;
  morning_hours: string;
  evening_hours: string;
  consultation_fee_inr: number;
}

export interface OlostepKnowledgeResult {
  source_url: string;
  query_or_target: string;
  provider: string;
  mode: "live" | "demo" | "error" | string;
  cached: boolean;
  services: string[];
  doctors: string[];
  opening_hours: string;
  appointment_policies: string;
  raw_excerpt: string;
  retrieved_at: string;
  expires_at: string;
  note?: string | null;
  error?: string | null;
}

export interface ClinicInfoResponse {
  clinic: {
    id: number;
    name: string;
    address: string;
    phone: string;
    hours_summary: string;
    consultation_fee_inr: number;
    services: string;
    emergency_note: string;
  };
  doctors: DoctorItem[];
  olostep_configured: boolean;
  source_knowledge: OlostepKnowledgeResult | null;
}

export interface DiscoveredCompany {
  company_name: string;
  domain: string;
  website: string;
  city: string;
  country: string;
  industry: string;
  employee_count_range: string;
  specialties: string[];
  description: string;
}

export interface CrustdataDiscoverResponse {
  query: string;
  domain?: string | null;
  provider: string;
  mode: "live" | "demo" | "error" | string;
  isolated_from_patients: boolean;
  private_contacts_redacted: boolean;
  retrieved_at: string;
  results: DiscoveredCompany[];
  note?: string | null;
  error?: string | null;
}

export interface CyberwaveTwinLogItem {
  id: number;
  event_type: string;
  asset_key?: string | null;
  twin_uuid?: string | null;
  token_number?: string | null;
  appointment_id?: number | null;
  status: string;
  mode: string;
  detail: string;
  created_at: string;
}

export interface CyberwaveStatusResponse {
  configured: boolean;
  sdk_installed: boolean;
  sdk_package: string;
  twin_id?: string | null;
  asset_key?: string | null;
  logs: CyberwaveTwinLogItem[];
}

export interface QueueTokenItem {
  id: number;
  token_number: string;
  token_date: string;
  status: "waiting" | "in_consultation" | "completed" | "skipped" | string;
  doctor_name: string;
  appointment_id?: number | null;
  issued_at: string;
}

export interface AppointmentItem {
  id: number;
  patient_name: string;
  patient_phone: string;
  doctor_id: number;
  doctor_name: string;
  appointment_date: string;
  time_slot: string;
  status: "pending_confirmation" | "confirmed" | "completed" | "cancelled" | string;
  reason: string;
  confirmed_by_patient: boolean;
  token_number?: string | null;
}

export interface DoctorAvailabilityItem {
  id: number;
  name: string;
  specialty: string;
  languages: string;
  available_days: string;
  morning_hours: string;
  evening_hours: string;
  consultation_fee_inr: number;
  works_on_date: boolean;
  available_slots: string[];
  booked_slots: string[];
}

export interface AvailabilityOverviewResponse {
  selected_date: string;
  upcoming_dates: Array<{
    date: string;
    label: string;
    weekday: string;
  }>;
  doctors: DoctorAvailabilityItem[];
}

export interface PreparedBookingResponse {
  doctor_id: number;
  doctor_name: string;
  specialty: string;
  consultation_fee_inr: number;
  appointment_date: string;
  time_slot: string;
  patient_name: string;
  patient_phone: string;
  visit_type: string;
  readback_summary: string;
  requires_confirmation: boolean;
}

export interface AppointmentAuditLogItem {
  id: number;
  appointment_id?: number | null;
  action: string;
  actor: string;
  doctor_id?: number | null;
  appointment_date?: string | null;
  time_slot?: string | null;
  patient_name?: string | null;
  token_number?: string | null;
  details: string;
  created_at: string;
}

export interface HumanReviewTaskItem {
  id: number;
  session_id: string;
  patient_name: string;
  reason: string;
  summary: string;
  status: "pending_review" | "approved" | "resolved" | string;
  mcp_provider: string;
  mcp_sync_status: string;
  mcp_note: string;
  created_at: string;
}

export interface BitsbeeStatusResponse {
  mcp: {
    provider: string;
    connected: boolean;
    tested: boolean;
    status: string;
    mcp_url?: string | null;
    note: string;
  };
  tasks: HumanReviewTaskItem[];
}
