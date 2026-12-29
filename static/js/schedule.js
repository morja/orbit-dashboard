/* Readable service schedules, built from the entries of service_schedules.py. */
import { locale, t } from './i18n.js';

const units = [
  [86400, 'Every day', 'Every {count} days'],
  [3600, 'Every hour', 'Every {count} hours'],
  [60, 'Every minute', 'Every {count} minutes'],
  [1, 'Every second', 'Every {count} seconds'],
];
const fixed = {always: 'Always on', startup: 'At startup', login: 'At login', webhook: 'By webhook', demand: 'On demand'};
const two = value => String(value).padStart(2, '0');

// 5 January 2025 was a Sunday, which is day 0 in every schedule.
const weekday = (day, style) => new Intl.DateTimeFormat(locale(), {weekday: style, timeZone: 'UTC'}).format(Date.UTC(2025, 0, 5 + day));
const monthDay = (month, day) => new Intl.DateTimeFormat(locale(), {month: 'long', day: 'numeric', timeZone: 'UTC'}).format(Date.UTC(2024, month - 1, day));

export function formatMoment(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString(locale(), {day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
}

function interval(seconds) {
  const [size, one, other] = units.find(([size]) => seconds % size === 0);
  return seconds === size ? t(one) : t(other, {count: seconds / size});
}

function calendar({hour, minute, weekdays, day, month}) {
  const time = hour == null ? t('hourly at :{minute}', {minute: two(minute)}) : `${two(hour)}:${two(minute)}`;
  if (weekdays) return `${weekdays.map(value => weekday(value, weekdays.length > 1 ? 'short' : 'long')).join(', ')} ${time}`;
  if (month) return `${monthDay(month, day)}, ${time}`;
  if (day) return t('Day {day} of the month, {time}', {day, time});
  return hour == null ? t('Hourly at :{minute}', {minute: two(minute)}) : t('Daily {time}', {time});
}

export function scheduleLabel(entries) {
  // Static files update on reload, the backend only on restart; an older one sends text.
  if (!Array.isArray(entries)) return String(entries ?? '');
  return entries.map(entry => entry.type === 'interval' ? interval(entry.seconds)
    : entry.type === 'calendar' ? calendar(entry)
      : entry.type === 'once' ? t('Once, {time}', {time: formatMoment(entry.at)})
        : fixed[entry.type] ? t(fixed[entry.type]) : entry.value).join('; ');
}
