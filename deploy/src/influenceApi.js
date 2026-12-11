import { API_BASE } from './apiConfig';

/** GET/POST an /influence/* route via ?route= so it works under any base path. */
export async function influenceApi(route, params = {}, init = {}) {
  const qs = new URLSearchParams({ route, ...params });
  const res = await fetch(`${API_BASE}?${qs}`, { credentials: 'include', ...init });
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new Error((body && body.error) || `HTTP ${res.status}`);
  return body;
}

export const CATEGORY_NAMES = {
  company_directorships: 'Company directorships',
  other_companies: 'Other companies & business entities',
  employment: 'Employment',
  trusts: 'Trusts',
  orgs_seeking_govt_funding: 'Organisations seeking government funding',
  real_property: 'Real property',
  retirement_schemes: 'Retirement schemes',
  investment_schemes: 'Managed investment schemes',
  debts_owed_to_member: 'Debts owed to the MP',
  debts_owed_by_member: 'Debts owed by the MP',
  overseas_travel: 'Overseas travel paid by others',
  gifts: 'Gifts',
  discharged_debts: 'Discharged debts',
  payments_for_activities: 'Payments for activities',
  other: 'Other',
};

export const money = (v) =>
  Number(v || 0).toLocaleString('en-NZ', { style: 'currency', currency: 'NZD', maximumFractionDigits: 0 });

/** "Miles ANDERSON" → "Miles Anderson"; keeps "McCallum", "van Velden", "Ngarewa-Packer" as given. */
export function nm(p) {
  const fix = (s) => (s && s === s.toUpperCase() && /[A-Z]/.test(s)
    ? s.toLowerCase().replace(/(^|[\s'’-])(\p{L})/gu, (m, a, b) => a + b.toUpperCase()).replace(/\bMc(\p{L})/gu, (m, c) => `Mc${c.toUpperCase()}`)
    : s || '');
  return `${fix(p.first_name)} ${fix(p.last_name)}`.trim();
}
