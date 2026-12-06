export interface HealthResponse {
  status: string;
  service: string;
  version: string;
  environment: string;
  demo_mode: boolean;
  clinic_name: string;
  database: {
    status: string;
    dialect: string;
    records: {
      clinics: number;
      doctors: number;
      patients: number;
      appointments: number;
      queue_tokens: number;
    };
  };
  integrations: {
    llm: {
      provider: string;
      mode: "demo" | "live" | string;
      configured: boolean;
      model: string;
      note: string;
    };
    voice: {
      mode: string;
      note: string;
    };
  };
}
