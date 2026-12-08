import http from 'k6/http';
import { check } from 'k6';

export default function () {
  const response = http.get('http://localhost:3333/api/quotes', { redirects: 0 });
  let quotes;
  try { quotes = response.json('quotes'); } catch {}
  check(response, {
    'quotes: HTTP 200': (res) => res.status === 200,
    'quotes: nonempty array': () => Array.isArray(quotes) && quotes.length > 0,
  });
}
