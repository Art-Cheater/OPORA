/** Подставляет телефоны и новости, которые задали в кабинете. */

export interface PhoneCard {
  title: string;
  note: string;
  phone: string;
  tel: string;
  hours: string;
}

export interface LiveNews {
  slug: string;
  date: string;
  title: string;
  lead: string;
  text?: string;
  image: string | null;
  images?: string[];
}

export interface PlanItem {
  address: string;
  deadline: string;
  count: number;
  length_km: number;
}

export interface WorkItem {
  text: string;
  image: string | null;
  images?: string[];
}

export interface LiveContent {
  phones: Record<string, PhoneCard>;
  schedule: {
    on_after_sunset: number;
    off_before_sunrise: number;
    days: { date: string; on: string; off: string }[];
  };
  news: LiveNews[];
  plans?: Record<string, PlanItem[]>;
  works?: WorkItem[];
}

let pending: Promise<LiveContent | null> | null = null;

export function loadContent(): Promise<LiveContent | null> {
  if (!pending) {
    pending = fetch('/api/content.json', { credentials: 'omit' })
      .then((response) => (response.ok ? response.json() : null))
      .catch(() => null);
  }
  return pending;
}

function escapeHtml(value: string) {
  return value.replace(/[&<>"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]!));
}

function photoList(item: { image: string | null; images?: string[] }) {
  if (item.images && item.images.length) return item.images;
  return item.image ? [item.image] : [];
}

function gallery(urls: string[]) {
  if (!urls.length) return '';
  const imgs = urls.map((src) => `<img src="${escapeHtml(src)}" alt="">`).join('');
  return urls.length === 1 ? imgs : `<div class="ks-photos">${imgs}</div>`;
}

function newsCard(item: LiveNews, heading: 'h2' | 'h3') {
  const date = new Intl.DateTimeFormat('ru-RU', {
    day: 'numeric',
    month: 'long',
    year: 'numeric',
  }).format(new Date(`${item.date}T00:00:00`));

  return `<article class="ks-card">
    <a href="/novosti/${escapeHtml(item.slug)}/">
      ${gallery(photoList(item))}
      <time datetime="${escapeHtml(item.date)}">${date}</time>
      <${heading}>${escapeHtml(item.title)}</${heading}>
      <p>${escapeHtml(item.lead)}</p>
    </a>
  </article>`;
}

function formatCount(value: number) {
  return `${new Intl.NumberFormat('ru-RU').format(value)} шт.`;
}

function formatKm(value: number) {
  return `${new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 }).format(value)} км`;
}

function planCard(item: PlanItem) {
  return `<li class="plan-card"><h3>${escapeHtml(item.address)}</h3><dl>
    <div><dt>Срок</dt><dd>${escapeHtml(item.deadline)}</dd></div>
    <div><dt>Светильники</dt><dd>${formatCount(item.count)}</dd></div>
    <div><dt>Сети</dt><dd>${formatKm(item.length_km)}</dd></div>
  </dl></li>`;
}

function plansHtml(plans: Record<string, PlanItem[]>) {
  return ['2026', '2027']
    .filter((year) => (plans[year] || []).length)
    .map((year) => `<section class="plan-year"><h2>План ${year}</h2><ul class="plan-list">${plans[year].map(planCard).join('')}</ul></section>`)
    .join('');
}

function workCard(item: WorkItem) {
  return `<article class="ks-card">${gallery(photoList(item))}<p class="ks-card__text">${escapeHtml(item.text)}</p></article>`;
}

export async function applyLiveContent() {
  const data = await loadContent();
  if (!data) return;
  document.querySelectorAll<HTMLElement>('[data-ks-phone]').forEach((el) => {
    const phone = data.phones[el.dataset.ksPhone || ''];
    if (!phone) return;
    const link = el.matches('a') ? el : el.querySelector('a');
    if (link instanceof HTMLAnchorElement && phone.tel) link.href = `tel:${phone.tel}`;
    const text = el.querySelector('[data-ks-phone-text]');
    if (text) text.textContent = phone.phone;
    else if (link && link.childElementCount === 0) link.textContent = phone.phone;
    const title = el.querySelector('.phone-card__title');
    if (title && phone.title) title.textContent = phone.title;
    const note = el.querySelector('[data-ks-phone-note]');
    if (note) note.textContent = phone.note;
    const hours = el.querySelector('[data-ks-phone-hours]');
    if (hours) hours.textContent = phone.hours;
    if (el.getAttribute('aria-label')?.startsWith('Позвонить')) {
      el.setAttribute('aria-label', `Позвонить диспетчеру ${phone.phone}`);
    }
  });
  document.querySelectorAll<HTMLElement>('[data-ks-news]').forEach((el) => {
    if (!data.news.length) return;
    const heading = el.dataset.ksNews === 'list' ? 'h2' : 'h3';
    const items = el.dataset.ksNews === 'home' ? data.news.slice(0, 3) : data.news;
    el.innerHTML = items.map((item) => newsCard(item, heading)).join('');
  });
  document.querySelectorAll<HTMLElement>('[data-ks-plans]').forEach((el) => {
    const html = plansHtml(data.plans || {});
    if (html) el.innerHTML = html;
  });
  document.querySelectorAll<HTMLElement>('[data-ks-works]').forEach((el) => {
    const works = data.works || [];
    if (!works.length) return;
    el.innerHTML = works.map(workCard).join('');
  });
}
