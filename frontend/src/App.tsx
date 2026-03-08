import { FormEvent, useEffect, useMemo, useState } from 'react';
import {
  ApiError,
  adminLogin,
  getCashDeskDocuments,
  getCashDesks,
  getAdminClients,
  getDocument,
  getDocs,
  getMe,
  getNomenclature,
  loginWithPassword,
  upsertAdminClient,
} from './api';
import type {
  AdminClient,
  CashDeskBalanceItem,
  DocumentDetails,
  DocumentSummary,
  MeResponse,
  NomenclatureBalanceItem,
  TokenPair,
} from './types';

const TOKEN_KEY = 'lk.tokens';
const ADMIN_TOKEN_KEY = 'lk.admin.token';

type Filters = {
  status: string;
  dateFrom: string;
  dateTo: string;
  search: string;
};

type ViewTab = 'documents' | 'nomenclature' | 'cash_desks';

const initialFilters: Filters = {
  status: '',
  dateFrom: '',
  dateTo: '',
  search: '',
};

function parseStoredTokens(): TokenPair | null {
  const raw = localStorage.getItem(TOKEN_KEY);
  if (!raw) return null;
  try {
    return JSON.parse(raw) as TokenPair;
  } catch {
    return null;
  }
}

function saveTokens(tokens: TokenPair | null) {
  if (!tokens) {
    localStorage.removeItem(TOKEN_KEY);
    return;
  }
  localStorage.setItem(TOKEN_KEY, JSON.stringify(tokens));
}

function parseAdminToken(): string {
  return localStorage.getItem(ADMIN_TOKEN_KEY) ?? '';
}

function saveAdminToken(token: string) {
  if (!token) {
    localStorage.removeItem(ADMIN_TOKEN_KEY);
    return;
  }
  localStorage.setItem(ADMIN_TOKEN_KEY, token);
}

function formatDate(value: string) {
  return new Date(value).toLocaleDateString('ru-RU');
}

function formatMoney(value: number, currency: string) {
  return new Intl.NumberFormat('ru-RU', { style: 'currency', currency }).format(value);
}

function typeLabel(value: string): string {
  const labels: Record<string, string> = {
    invoice: 'Заказ покупателя',
    expense: 'Расход',
    receipt: 'Приход',
    waybill: 'Накладная',
    act: 'Акт',
    upd: 'УПД',
    sf: 'СФ',
    payment: 'Платеж',
  };
  return labels[value] ?? value;
}

function statusLabel(value: string): string {
  const labels: Record<string, string> = {
    unpaid: 'Не оплачен',
    partially_paid: 'Частично оплачен',
    paid: 'Оплачен',
    posted: 'Проведен',
    not_posted: 'Не проведен',
    canceled: 'Отменен',
  };
  return labels[value] ?? value;
}

function accountStatusLabel(value: string): string {
  if (value === 'active') return 'Активен';
  if (value === 'blocked') return 'Заблокирован';
  return value;
}

function optionalText(value: string | null | undefined): string {
  if (!value) return '—';
  return value;
}

function looksLikeGuid(value: string): boolean {
  return /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value.trim());
}

function looksLikeTechnicalODataName(value: string): boolean {
  const normalized = value.trim();
  if (!normalized) return false;
  if (/^standardodata\./i.test(normalized)) return true;
  return /^(Catalog_|Document_|AccumulationRegister_|InformationRegister_|AccountingRegister_)/i.test(normalized);
}

function looksLikeBankCatalogName(value: string): boolean {
  const normalized = value.trim().toLowerCase();
  if (!normalized) return false;
  if (!looksLikeTechnicalODataName(value)) return false;
  return normalized.includes('банковск') || normalized.includes('bank');
}

export default function App() {
  const [tokens, setTokens] = useState<TokenPair | null>(() => parseStoredTokens());
  const [me, setMe] = useState<MeResponse | null>(null);
  const [docs, setDocs] = useState<DocumentSummary[]>([]);
  const [selected, setSelected] = useState<DocumentDetails | null>(null);
  const [nomenclature, setNomenclature] = useState<NomenclatureBalanceItem[]>([]);
  const [cashDesks, setCashDesks] = useState<CashDeskBalanceItem[]>([]);
  const [selectedCashDesk, setSelectedCashDesk] = useState<CashDeskBalanceItem | null>(null);
  const [cashDeskDocuments, setCashDeskDocuments] = useState<DocumentSummary[]>([]);
  const [cashDeskLoading, setCashDeskLoading] = useState(false);
  const [activeTab, setActiveTab] = useState<ViewTab>('documents');

  const [inn, setInn] = useState('7701234567');
  const [password, setPassword] = useState('12345678');

  const [filters, setFilters] = useState<Filters>(initialFilters);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>('');

  const [adminUsername, setAdminUsername] = useState('admin');
  const [adminPassword, setAdminPassword] = useState('admin12345');
  const [adminAccessToken, setAdminAccessToken] = useState<string>(() => parseAdminToken());
  const [adminClients, setAdminClients] = useState<AdminClient[]>([]);
  const [adminInnFilter, setAdminInnFilter] = useState('');
  const [adminLoading, setAdminLoading] = useState(false);
  const [adminError, setAdminError] = useState('');
  const [adminNotice, setAdminNotice] = useState('');
  const [adminFormInn, setAdminFormInn] = useState('');
  const [adminFormName, setAdminFormName] = useState('');
  const [adminFormStatus, setAdminFormStatus] = useState<'active' | 'blocked'>('active');
  const [adminFormEmail, setAdminFormEmail] = useState('');

  async function loadProfileAndDocs(activeTokens: TokenPair) {
    const [meResponse, docsResponse, nomenclatureResponse, cashDesksResponse] = await Promise.all([
      getMe(activeTokens.accessToken),
      getDocs(activeTokens.accessToken, { type: 'invoice', page: 1, pageSize: 25 }),
      getNomenclature(activeTokens.accessToken).catch(() => ({ items: [], total: 0 })),
      getCashDesks(activeTokens.accessToken).catch(() => ({ items: [], total: 0 })),
    ]);
    const filteredCashDesks = cashDesksResponse.items.filter((desk) => !looksLikeBankCatalogName(desk.name));
    setMe(meResponse);
    setDocs(docsResponse.items);
    setNomenclature(nomenclatureResponse.items);
    setCashDesks(filteredCashDesks);
    setSelectedCashDesk(null);
    setCashDeskDocuments([]);
  }

  useEffect(() => {
    if (!tokens) return;

    setLoading(true);
    setError('');

    loadProfileAndDocs(tokens)
      .catch((err) => {
        setError(err instanceof ApiError ? err.message : 'Ошибка загрузки данных');
      })
      .finally(() => setLoading(false));
  }, [tokens]);

  useEffect(() => {
    if (!adminAccessToken) return;
    void loadAdminClients('', adminAccessToken);
  }, [adminAccessToken]);

  async function handlePasswordLogin(e: FormEvent) {
    e.preventDefault();
    setError('');
    setLoading(true);

    try {
      const tokenPair = await loginWithPassword(inn, password);
      setTokens(tokenPair);
      saveTokens(tokenPair);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Ошибка авторизации');
    } finally {
      setLoading(false);
    }
  }

  async function loadDocsByFilter(e?: FormEvent) {
    e?.preventDefault();
    if (!tokens) return;

    setLoading(true);
    setError('');

    try {
      const response = await getDocs(tokens.accessToken, {
        type: 'invoice',
        ...filters,
        page: 1,
        pageSize: 50,
      });
      setDocs(response.items);
      setSelected(null);
      setActiveTab('documents');
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Не удалось загрузить документы');
    } finally {
      setLoading(false);
    }
  }

  async function openDocument(docId: string, docType?: string) {
    if (!tokens) return;

    setLoading(true);
    setError('');

    try {
      const details = await getDocument(tokens.accessToken, docId, docType);
      setSelected(details);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Не удалось открыть документ');
    } finally {
      setLoading(false);
    }
  }

  async function openCashDeskDocuments(desk: CashDeskBalanceItem) {
    if (!tokens) return;

    setCashDeskLoading(true);
    setError('');
    setSelectedCashDesk(desk);

    try {
      const cashDeskName = (looksLikeGuid(desk.name) || looksLikeTechnicalODataName(desk.name))
        ? undefined
        : desk.name;
      const response = await getCashDeskDocuments(tokens.accessToken, desk.id, cashDeskName);
      setCashDeskDocuments(response.items);
    } catch (err) {
      setCashDeskDocuments([]);
      setError(err instanceof ApiError ? err.message : 'Не удалось загрузить документы кассы');
    } finally {
      setCashDeskLoading(false);
    }
  }

  function logout() {
    setTokens(null);
    saveTokens(null);
    setMe(null);
    setDocs([]);
    setSelected(null);
    setNomenclature([]);
    setCashDesks([]);
    setSelectedCashDesk(null);
    setCashDeskDocuments([]);
    setCashDeskLoading(false);
    setActiveTab('documents');
    setFilters(initialFilters);
  }

  async function loadAdminClients(filterInn = adminInnFilter, tokenOverride?: string) {
    const token = tokenOverride ?? adminAccessToken;
    if (!token) return;

    setAdminLoading(true);
    setAdminError('');
    try {
      const response = await getAdminClients(token, {
        inn: filterInn || undefined,
        page: 1,
        pageSize: 50,
      });
      setAdminClients(response.items);
      setAdminNotice(`Найдено клиентов: ${response.total}`);
    } catch (err) {
      const message = err instanceof ApiError ? err.message : 'Ошибка загрузки клиентов';
      setAdminError(message);
      if (err instanceof ApiError && err.status === 401) {
        setAdminAccessToken('');
        saveAdminToken('');
      }
    } finally {
      setAdminLoading(false);
    }
  }

  async function handleAdminLogin(e: FormEvent) {
    e.preventDefault();
    setAdminLoading(true);
    setAdminError('');
    setAdminNotice('');
    try {
      const auth = await adminLogin(adminUsername, adminPassword);
      setAdminAccessToken(auth.accessToken);
      saveAdminToken(auth.accessToken);
      setAdminNotice('Вход выполнен');
    } catch (err) {
      setAdminError(err instanceof ApiError ? err.message : 'Не удалось войти');
    } finally {
      setAdminLoading(false);
    }
  }

  function handleAdminLogout() {
    setAdminAccessToken('');
    saveAdminToken('');
    setAdminClients([]);
    setAdminError('');
    setAdminNotice('Вы вышли из админ-панели');
  }

  async function handleAdminSaveClient(e: FormEvent) {
    e.preventDefault();
    if (!adminAccessToken) return;

    if (!(adminFormInn.length === 10 || adminFormInn.length === 12)) {
      setAdminError('ИНН должен содержать 10 или 12 цифр');
      return;
    }

    setAdminLoading(true);
    setAdminError('');
    setAdminNotice('');

    try {
      await upsertAdminClient(adminAccessToken, {
        inn: adminFormInn,
        displayName: adminFormName || null,
        status: adminFormStatus,
        otpEmails: adminFormEmail ? [adminFormEmail] : [],
        otpPhones: [],
        organizationIds: [],
        contractIds: [],
      });
      setAdminNotice('Клиент сохранен');
      await loadAdminClients(adminInnFilter);
    } catch (err) {
      setAdminError(err instanceof ApiError ? err.message : 'Не удалось сохранить клиента');
    } finally {
      setAdminLoading(false);
    }
  }

  const title = useMemo(() => {
    if (!me) return 'Личный кабинет клиента';
    return `${me.displayName} (${me.inn})`;
  }, [me]);

  const selectedVatTotal = useMemo(() => {
    if (!selected) return 0;
    if (selected.vatTotal !== null && selected.vatTotal !== undefined) {
      return selected.vatTotal;
    }
    return selected.lines.reduce((sum, line) => sum + (line.vatAmount ?? 0), 0);
  }, [selected]);

  if (!tokens) {
    return (
      <div className="screen auth-screen">
        <div className="auth-card">
          <h1>Личный кабинет клиента</h1>
          <p>Вход по ИНН и паролю</p>
          <form onSubmit={handlePasswordLogin} className="stack">
            <label>
              ИНН
              <input
                value={inn}
                onChange={(e) => setInn(e.target.value.replace(/\D/g, ''))}
                placeholder="10 или 12 цифр"
                minLength={10}
                maxLength={12}
                required
              />
            </label>
            <label>
              Пароль
              <input
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Пароль"
                minLength={8}
                required
              />
            </label>
            <button type="submit" disabled={loading}>
              {loading ? 'Вход...' : 'Войти'}
            </button>
            <p className="muted">Демо-пароль по умолчанию: 12345678</p>
          </form>

          {error ? <div className="error-box">{error}</div> : null}
        </div>
      </div>
    );
  }

  return (
    <div className="screen">
      <header className="topbar">
        <div>
          <h1>{title}</h1>
          <p>DealerTile • ЛК клиента</p>
        </div>
        <button className="ghost" onClick={logout}>
          Выйти
        </button>
      </header>

      {error ? <div className="error-box wide">{error}</div> : null}

      <section className="panel profile">
        <h2>Карточка клиента</h2>
        <div className="profile-grid">
          <div>
            <strong>Клиент:</strong>
            <p>Наименование: {optionalText(me?.displayName)}</p>
            <p>ИНН: {optionalText(me?.inn)}</p>
          </div>
          <div>
            <strong>Организации:</strong>
            <ul>
              {me?.organizations.map((org) => (
                <li key={org.id}>
                  {org.name} ({org.inn})
                </li>
              ))}
              {!me?.organizations.length ? <li>—</li> : null}
            </ul>
          </div>
          <div>
            <strong>Договоры:</strong>
            <ul>
              {me?.contracts.map((contract) => (
                <li key={contract.id}>
                  {contract.number} от {formatDate(contract.date)}
                </li>
              ))}
              {!me?.contracts.length ? <li>—</li> : null}
            </ul>
          </div>
          <div>
            <strong>Менеджер:</strong>
            <p>ФИО: {optionalText(me?.managerName)}</p>
            <p>Email: {optionalText(me?.managerEmail)}</p>
            <p>Телефон: {optionalText(me?.managerPhone)}</p>
          </div>
        </div>
      </section>

      <section className="panel menu-panel">
        <div className="menu-tabs">
          <button
            type="button"
            className={activeTab === 'documents' ? 'menu-button active' : 'menu-button'}
            onClick={() => setActiveTab('documents')}
          >
            Документы
          </button>
          <button
            type="button"
            className={activeTab === 'nomenclature' ? 'menu-button active' : 'menu-button'}
            onClick={() => setActiveTab('nomenclature')}
          >
            Номенклатура
          </button>
          <button
            type="button"
            className={activeTab === 'cash_desks' ? 'menu-button active' : 'menu-button'}
            onClick={() => setActiveTab('cash_desks')}
          >
            Кассы
          </button>
        </div>
      </section>

      {activeTab === 'documents' ? (
        <>
          <section className="panel">
            <h2>Реестр документов</h2>

            <form className="filters" onSubmit={loadDocsByFilter}>
              <select value={filters.status} onChange={(e) => setFilters((s) => ({ ...s, status: e.target.value }))}>
                <option value="">Все статусы</option>
                <option value="unpaid">Не оплачен</option>
                <option value="partially_paid">Частично оплачен</option>
                <option value="paid">Оплачен</option>
                <option value="posted">Проведен</option>
              </select>

              <input
                type="date"
                value={filters.dateFrom}
                onChange={(e) => setFilters((s) => ({ ...s, dateFrom: e.target.value }))}
              />
              <input
                type="date"
                value={filters.dateTo}
                onChange={(e) => setFilters((s) => ({ ...s, dateTo: e.target.value }))}
              />
              <input
                placeholder="Поиск: номер/комментарий"
                value={filters.search}
                onChange={(e) => setFilters((s) => ({ ...s, search: e.target.value }))}
              />
              <button type="submit" disabled={loading}>
                Применить
              </button>
            </form>

            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Дата</th>
                    <th>Номер</th>
                    <th>Тип</th>
                    <th>Сумма</th>
                    <th>Валюта</th>
                    <th>Статус</th>
                    <th>Состояние заказа</th>
                  </tr>
                </thead>
                <tbody>
                  {docs.map((doc) => (
                    <tr key={doc.id} onClick={() => openDocument(doc.id, doc.type)}>
                      <td>{formatDate(doc.date)}</td>
                      <td>{doc.number}</td>
                      <td>{typeLabel(doc.type)}</td>
                      <td>{formatMoney(doc.totalAmount, doc.currency)}</td>
                      <td>{doc.currency}</td>
                      <td>{statusLabel(doc.status)}</td>
                      <td>{optionalText(doc.orderStatus)}</td>
                    </tr>
                  ))}
                  {!docs.length ? (
                    <tr>
                      <td colSpan={7} className="muted center">
                        Документы не найдены
                      </td>
                    </tr>
                  ) : null}
                </tbody>
              </table>
            </div>
          </section>

          {selected ? (
            <section className="panel">
              <div className="doc-head">
                <div>
                  <h2>
                    {typeLabel(selected.type)} №{selected.number}
                  </h2>
                  <p>
                    от {formatDate(selected.date)} • {formatMoney(selected.totalAmount, selected.currency)}
                  </p>
                  <p>Клиент: {optionalText(me?.displayName)}</p>
                  <p>Контрагент: {selected.counterpartyName}</p>
                  <p>Статус: {statusLabel(selected.status)}</p>
                  <p>Состояние заказа: {optionalText(selected.orderStatus)}</p>
                </div>
              </div>

              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>Номенклатура</th>
                      <th>Кол-во</th>
                      <th>Ед.</th>
                      <th>Цена</th>
                      <th>Сумма</th>
                      <th>Ставка НДС</th>
                      <th>Сумма НДС</th>
                    </tr>
                  </thead>
                  <tbody>
                    {selected.lines.map((line) => (
                      <tr key={`${selected.id}-${line.lineNo}`}>
                        <td>{line.lineNo}</td>
                        <td>{line.itemName}</td>
                        <td>{line.quantity}</td>
                        <td>{line.unit ?? '—'}</td>
                        <td>{line.unitPrice.toLocaleString('ru-RU')}</td>
                        <td>{line.lineAmount.toLocaleString('ru-RU')}</td>
                        <td>{line.vatRate ?? '—'}</td>
                        <td>{line.vatAmount !== null && line.vatAmount !== undefined ? line.vatAmount.toLocaleString('ru-RU') : '—'}</td>
                      </tr>
                    ))}
                    {!selected.lines.length ? (
                      <tr>
                        <td colSpan={8} className="muted center">
                          Позиции документа не получены из 1С
                        </td>
                      </tr>
                    ) : null}
                  </tbody>
                </table>
              </div>

              <div className="doc-totals">
                <p>
                  <span>НДС итого:</span>
                  <strong>{formatMoney(selectedVatTotal, selected.currency)}</strong>
                </p>
                <p>
                  <span>Итого:</span>
                  <strong>{formatMoney(selected.totalAmount, selected.currency)}</strong>
                </p>
              </div>
            </section>
          ) : null}
        </>
      ) : null}

      {activeTab === 'nomenclature' ? (
        <section className="panel">
          <h2>Справочник номенклатуры</h2>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Наименование</th>
                  <th>Артикул</th>
                  <th>Ед.</th>
                  <th>Остаток</th>
                </tr>
              </thead>
              <tbody>
                {nomenclature.map((item) => (
                  <tr key={item.id}>
                    <td>{item.name}</td>
                    <td>{optionalText(item.article)}</td>
                    <td>{optionalText(item.unit)}</td>
                    <td>{item.stockBalance.toLocaleString('ru-RU')}</td>
                  </tr>
                ))}
                {!nomenclature.length ? (
                  <tr>
                    <td colSpan={4} className="muted center">
                      Справочник номенклатуры пуст
                    </td>
                  </tr>
                ) : null}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}

      {activeTab === 'cash_desks' ? (
        <section className="panel">
          <h2>Справочник касс</h2>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Касса</th>
                  <th>Валюта</th>
                  <th>Остаток</th>
                </tr>
              </thead>
                <tbody>
                  {cashDesks.map((desk) => (
                  <tr
                    key={desk.id}
                    onClick={() => void openCashDeskDocuments(desk)}
                    className={selectedCashDesk?.id === desk.id ? 'selected-row' : undefined}
                  >
                    <td>{desk.name}</td>
                    <td>{desk.currency}</td>
                    <td>{formatMoney(desk.balance, desk.currency || 'RUB')}</td>
                  </tr>
                ))}
                {!cashDesks.length ? (
                  <tr>
                    <td colSpan={3} className="muted center">
                      Справочник касс пуст
                    </td>
                  </tr>
                ) : null}
              </tbody>
            </table>
          </div>

          {selectedCashDesk ? (
            <div className="cash-docs">
              <h3>Документы кассы: {selectedCashDesk.name}</h3>
              {cashDeskLoading ? <p className="muted">Загрузка документов...</p> : null}
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Дата</th>
                      <th>Номер</th>
                      <th>Тип</th>
                      <th>Сумма</th>
                      <th>Статус</th>
                    </tr>
                  </thead>
                  <tbody>
                    {cashDeskDocuments.map((doc) => (
                      <tr
                        key={doc.id}
                        onClick={() => {
                          setActiveTab('documents');
                          void openDocument(doc.id, doc.type);
                        }}
                      >
                        <td>{formatDate(doc.date)}</td>
                        <td>{doc.number}</td>
                        <td>{typeLabel(doc.type)}</td>
                        <td>{formatMoney(doc.totalAmount, doc.currency)}</td>
                        <td>{statusLabel(doc.status)}</td>
                      </tr>
                    ))}
                    {!cashDeskLoading && !cashDeskDocuments.length ? (
                      <tr>
                        <td colSpan={5} className="muted center">
                          По выбранной кассе документы не найдены
                        </td>
                      </tr>
                    ) : null}
                  </tbody>
                </table>
              </div>
            </div>
          ) : null}
        </section>
      ) : null}

      <section className="panel admin">
        <h2>Админ-панель</h2>
        {!adminAccessToken ? (
          <form className="admin-login" onSubmit={handleAdminLogin}>
            <label>
              Логин
              <input
                value={adminUsername}
                onChange={(e) => setAdminUsername(e.target.value)}
                placeholder="admin"
                required
              />
            </label>
            <label>
              Пароль
              <input
                type="password"
                value={adminPassword}
                onChange={(e) => setAdminPassword(e.target.value)}
                placeholder="admin password"
                required
              />
            </label>
            <button type="submit" disabled={adminLoading}>
              {adminLoading ? 'Вход...' : 'Войти в админ-панель'}
            </button>
            {adminError ? <div className="error-box">{adminError}</div> : null}
            <p className="muted">После входа откроется список клиентов и форма быстрого добавления.</p>
          </form>
        ) : (
          <div className="admin-grid">
            <div className="admin-card">
              <div className="admin-toolbar">
                <input
                  value={adminInnFilter}
                  onChange={(e) => setAdminInnFilter(e.target.value.replace(/\D/g, ''))}
                  placeholder="Фильтр по ИНН"
                />
                <button onClick={() => void loadAdminClients(adminInnFilter)} disabled={adminLoading}>
                  Найти
                </button>
                <button className="ghost" onClick={() => void loadAdminClients('')} disabled={adminLoading}>
                  Обновить
                </button>
                <button className="ghost" onClick={handleAdminLogout}>
                  Выйти
                </button>
              </div>

              {adminError ? <div className="error-box">{adminError}</div> : null}
              {adminNotice ? <p className="muted">{adminNotice}</p> : null}

              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>ИНН</th>
                      <th>Название</th>
                      <th>Статус</th>
                    </tr>
                  </thead>
                  <tbody>
                    {adminClients.map((client) => (
                      <tr key={client.clientId}>
                        <td>{client.inn}</td>
                        <td>{client.displayName || '—'}</td>
                        <td>
                          <span className={`badge ${client.status}`}>{accountStatusLabel(client.status)}</span>
                        </td>
                      </tr>
                    ))}
                    {!adminClients.length ? (
                      <tr>
                        <td colSpan={3} className="muted center">
                          Клиенты не найдены
                        </td>
                      </tr>
                    ) : null}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="admin-card">
              <h3>Добавить или обновить клиента</h3>
              <form className="stack" onSubmit={handleAdminSaveClient}>
                <label>
                  ИНН
                  <input
                    value={adminFormInn}
                    onChange={(e) => setAdminFormInn(e.target.value.replace(/\D/g, ''))}
                    placeholder="10 или 12 цифр"
                    minLength={10}
                    maxLength={12}
                    required
                  />
                </label>
                <label>
                  Название клиента
                  <input
                    value={adminFormName}
                    onChange={(e) => setAdminFormName(e.target.value)}
                    placeholder="ООО Ромашка"
                  />
                </label>
                <label>
                  Email для уведомлений
                  <input
                    type="email"
                    value={adminFormEmail}
                    onChange={(e) => setAdminFormEmail(e.target.value)}
                    placeholder="client@example.ru"
                  />
                </label>
                <label>
                  Статус
                  <select
                    value={adminFormStatus}
                    onChange={(e) => setAdminFormStatus(e.target.value as 'active' | 'blocked')}
                  >
                    <option value="active">Активен</option>
                    <option value="blocked">Заблокирован</option>
                  </select>
                </label>
                <button type="submit" disabled={adminLoading}>
                  {adminLoading ? 'Сохранение...' : 'Сохранить клиента'}
                </button>
              </form>
            </div>
          </div>
        )}
      </section>

      {loading ? <div className="loading">Загрузка...</div> : null}
    </div>
  );
}
