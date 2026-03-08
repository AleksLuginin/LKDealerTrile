import type {
  AdminClientListResponse,
  AdminClientUpsertRequest,
  AdminTokenPair,
  CashDeskBalanceResponse,
  CashDeskDocumentsResponse,
  DocumentDetails,
  DocsResponse,
  MeResponse,
  NomenclatureBalanceResponse,
  TokenPair,
} from './types';

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '/api/v1';

function looksLikeTechnicalODataName(value: string): boolean {
  const normalized = value.trim();
  if (!normalized) return false;
  if (/^standardodata\./i.test(normalized)) return true;
  return /^(Catalog_|Document_|AccumulationRegister_|InformationRegister_|AccountingRegister_)/i.test(normalized);
}

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function request<T>(
  path: string,
  options: RequestInit = {},
  accessToken?: string,
): Promise<T> {
  const headers = new Headers(options.headers ?? {});
  headers.set('Content-Type', 'application/json');
  if (accessToken) {
    headers.set('Authorization', `Bearer ${accessToken}`);
  }

  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
  });

  if (!response.ok) {
    let message = `HTTP ${response.status}`;
    try {
      const json = await response.json();
      message = json?.message ?? json?.detail ?? message;
    } catch {
      // ignore
    }
    throw new ApiError(message, response.status);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export async function requestOtp(inn: string, channel: 'email' | 'sms' = 'email') {
  return request<{
    requestId: string;
    ttlSeconds: number;
    resendAfterSeconds: number;
    maskedDestination?: string;
    debugCode?: string;
  }>('/auth/request-otp', {
    method: 'POST',
    body: JSON.stringify({ inn, channel }),
  });
}

export async function verifyOtp(inn: string, requestId: string, code: string) {
  return request<TokenPair>('/auth/verify-otp', {
    method: 'POST',
    body: JSON.stringify({ inn, requestId, code }),
  });
}

export async function loginWithPassword(inn: string, password: string) {
  return request<TokenPair>('/auth/login', {
    method: 'POST',
    body: JSON.stringify({ inn, password }),
  });
}

export async function refreshToken(refreshToken: string) {
  return request<TokenPair>('/auth/refresh', {
    method: 'POST',
    body: JSON.stringify({ refreshToken }),
  });
}

export async function getMe(accessToken: string) {
  return request<MeResponse>('/me', {}, accessToken);
}

export async function getDocs(
  accessToken: string,
  query: {
    type?: string;
    status?: string;
    dateFrom?: string;
    dateTo?: string;
    search?: string;
    page?: number;
    pageSize?: number;
  },
) {
  const params = new URLSearchParams();
  Object.entries(query).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') {
      params.set(key, String(value));
    }
  });
  return request<DocsResponse>(`/docs?${params.toString()}`, {}, accessToken);
}

export async function getDocument(accessToken: string, docId: string, docType?: string) {
  const suffix = docType ? `?type=${encodeURIComponent(docType)}` : '';
  return request<DocumentDetails>(`/docs/${docId}${suffix}`, {}, accessToken);
}

export async function getNomenclature(accessToken: string, search?: string) {
  const params = new URLSearchParams();
  if (search) params.set('search', search);
  const suffix = params.size ? `?${params.toString()}` : '';
  return request<NomenclatureBalanceResponse>(`/catalogs/nomenclature${suffix}`, {}, accessToken);
}

export async function getCashDesks(accessToken: string, search?: string) {
  const params = new URLSearchParams();
  if (search) params.set('search', search);
  const suffix = params.size ? `?${params.toString()}` : '';
  return request<CashDeskBalanceResponse>(`/catalogs/cash-desks${suffix}`, {}, accessToken);
}

export async function getCashDeskDocuments(
  accessToken: string,
  cashDeskId: string,
  cashDeskName?: string,
) {
  const params = new URLSearchParams();
  if (cashDeskName && !looksLikeTechnicalODataName(cashDeskName)) {
    params.set('cashDeskName', cashDeskName);
  }
  const suffix = params.size ? `?${params.toString()}` : '';
  return request<CashDeskDocumentsResponse>(
    `/catalogs/cash-desks/${encodeURIComponent(cashDeskId)}/documents${suffix}`,
    {},
    accessToken,
  );
}

export async function downloadFile(
  accessToken: string,
  path: string,
  fallbackFileName: string,
): Promise<void> {
  const response = await fetch(`${API_BASE}${path}`, {
    headers: {
      Authorization: `Bearer ${accessToken}`,
    },
  });

  if (!response.ok) {
    throw new ApiError(`Download failed (${response.status})`, response.status);
  }

  const blob = await response.blob();
  const contentDisposition = response.headers.get('Content-Disposition');
  const fileNameMatch = contentDisposition?.match(/filename="?([^\"]+)"?/i);
  const fileName = fileNameMatch?.[1] ?? fallbackFileName;

  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = fileName;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

export async function adminLogin(username: string, password: string) {
  return request<AdminTokenPair>('/admin/auth/login', {
    method: 'POST',
    body: JSON.stringify({ username, password }),
  });
}

export async function getAdminClients(
  accessToken: string,
  query: { inn?: string; page?: number; pageSize?: number } = {},
) {
  const params = new URLSearchParams();
  if (query.inn) params.set('inn', query.inn);
  if (query.page) params.set('page', String(query.page));
  if (query.pageSize) params.set('pageSize', String(query.pageSize));

  const suffix = params.size ? `?${params.toString()}` : '';
  return request<AdminClientListResponse>(`/admin/clients${suffix}`, {}, accessToken);
}

export async function upsertAdminClient(accessToken: string, payload: AdminClientUpsertRequest) {
  return request('/admin/clients', {
    method: 'POST',
    body: JSON.stringify(payload),
  }, accessToken);
}
