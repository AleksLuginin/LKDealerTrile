export type TokenPair = {
  accessToken: string;
  tokenType: 'Bearer';
  expiresIn: number;
  refreshToken: string;
  refreshExpiresIn: number;
};

export type AdminTokenPair = TokenPair & {
  roles: string[];
  permissions: string[];
};

export type AdminClient = {
  clientId: string;
  inn: string;
  displayName?: string | null;
  status: 'active' | 'blocked';
  otpEmails?: string[];
  otpPhones?: string[];
  organizationIds?: string[];
  contractIds?: string[];
  createdAt?: string;
  updatedAt?: string;
};

export type AdminClientListResponse = {
  items: AdminClient[];
  page: number;
  pageSize: number;
  total: number;
};

export type AdminClientUpsertRequest = {
  inn: string;
  displayName?: string | null;
  status: 'active' | 'blocked';
  otpEmails: string[];
  otpPhones: string[];
  organizationIds: string[];
  contractIds: string[];
};

export type MeResponse = {
  clientId: string;
  inn: string;
  displayName: string;
  managerName: string | null;
  managerEmail: string | null;
  managerPhone: string | null;
  organizations: Array<{ id: string; name: string; inn: string }>;
  contracts: Array<{ id: string; number: string; date: string }>;
};

export type DocumentSummary = {
  id: string;
  date: string;
  number: string;
  type: string;
  totalAmount: number;
  currency: string;
  status: string;
  orderStatus?: string | null;
  contractName?: string | null;
  warehouseOrObject?: string | null;
  comment?: string | null;
  lastChangedAt: string;
};

export type DocumentLine = {
  lineNo: number;
  itemCode?: string | null;
  itemName: string;
  quantity: number;
  unit?: string | null;
  unitPrice: number;
  lineAmount: number;
  vatRate?: string | null;
  vatAmount?: number | null;
};

export type DocumentDetails = DocumentSummary & {
  counterpartyName: string;
  contractNumber?: string | null;
  paymentStatus?: string | null;
  vatTotal?: number | null;
  lines: DocumentLine[];
};

export type DocsResponse = {
  items: DocumentSummary[];
  page: number;
  pageSize: number;
  total: number;
  summary: {
    unpaidTotal: number;
    docsCount: number;
  };
};

export type NomenclatureBalanceItem = {
  id: string;
  name: string;
  article?: string | null;
  unit?: string | null;
  stockBalance: number;
};

export type NomenclatureBalanceResponse = {
  items: NomenclatureBalanceItem[];
  total: number;
};

export type CashDeskBalanceItem = {
  id: string;
  name: string;
  currency: string;
  balance: number;
};

export type CashDeskBalanceResponse = {
  items: CashDeskBalanceItem[];
  total: number;
};

export type CashDeskDocumentsResponse = {
  cashDeskId: string;
  cashDeskName?: string | null;
  items: DocumentSummary[];
  total: number;
};
