import http from 'k6/http';
import { check, fail } from 'k6';
import exec from 'k6/execution';
import { Gauge } from 'k6/metrics';

const scenarioStart = new Gauge('scenario_start_ms');

const BASE = 'http://localhost:3333';
const rates = (__ENV.CAPACITY_RATES || '50,125,200,275,350').split(',').map(Number);
const plateau = Number(__ENV.PLATEAU_SECONDS || 24);
if (rates.length !== 5 || rates.some((rate, i) =>
  !Number.isInteger(rate) || rate <= 0 || rate % 5 || (i > 0 && rate <= rates[i - 1]))) {
  throw new Error('CAPACITY_RATES requires five increasing positive multiples of 5');
}
if (!Number.isInteger(plateau) || plateau < 4) {
  throw new Error('PLATEAU_SECONDS must be an integer of at least 4');
}

function scenario(exec, share, vus) {
  return {
    executor: 'ramping-arrival-rate',
    exec,
    startRate: rates[0] * share / 5,
    timeUnit: '1s',
    preAllocatedVUs: vus,
    gracefulStop: '5s',
    stages: rates.flatMap((rate) => {
      const target = rate * share / 5;
      return [{ target, duration: '2s' }, { target, duration: `${plateau}s` }];
    }),
  };
}

export const options = {
  scenarios: {
    read: scenario('read', 4, 240),
    write: scenario('write', 1, 120),
  },
  thresholds: {
    http_req_duration: ['p(95)<150', 'p(99)<300'],
    http_req_failed: ['rate<0.01'],
    checks: ['rate>0.99'],
  },
};

function request(method, path, operation, status, validate, token, body) {
  const headers = {};
  if (token) headers.Authorization = `Token ${token}`;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const tags = { name: operation };
  const response = http.request(method, BASE + path, body === undefined ? null : JSON.stringify(body), {
    headers, tags, redirects: 0, timeout: '4s', responseCallback: http.expectedStatuses(status),
  });
  let json;
  try { json = response.json(); } catch { /* Invalid JSON fails the contract check. */ }
  const ok = check(response, {
    [`${operation}: HTTP ${status}`]: (res) => res.status === status,
    [`${operation}: response contract`]: () => validate(json),
  }, tags);
  return { ok, json, status: response.status };
}

const validId = (id) => Number.isSafeInteger(id) && id > 0;
const validRating = (rating) => validId(rating?.id) && validId(rating.pizza_id)
  && Number.isInteger(rating.stars) && rating.stars >= 1 && rating.stars <= 5;

export function setup() {
  const credentials = {
    username: `k6_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`,
    password: 'Local_k6_quickpizza_123',
  };
  const registration = request('POST', '/api/users', 'register', 201,
    (json) => validId(json?.id) && json.username === credentials.username, null, credentials);
  if (!registration.ok) fail(`Registration failed (HTTP ${registration.status})`);
  const login = request('POST', '/api/users/token/login', 'login', 200,
    (json) => typeof json?.token === 'string' && json.token.trim().length > 0, null, credentials);
  if (!login.ok) fail(`Login failed (HTTP ${login.status})`);
  return { token: login.json.token };
}

export function read({ token }) {
  markStart();
  request('GET', '/api/quotes', 'quotes', 200,
    (json) => Array.isArray(json?.quotes) && json.quotes.length > 0
      && json.quotes.every((quote) => typeof quote === 'string'));
  request('GET', '/api/ratings', 'read_ratings', 200,
    (json) => Array.isArray(json?.ratings) && json.ratings.every(validRating), token);
}

function markStart() {
  if (exec.scenario.iterationInTest === 0) scenarioStart.add(exec.scenario.startTime);
}

function randomInt(min, max) {
  return min + Math.floor(Math.random() * (max - min + 1));
}

export function write({ token }) {
  markStart();
  const pizza = request('POST', '/api/pizza', 'pizza', 200,
    (json) => validId(json?.pizza?.id) && typeof json.pizza.name === 'string'
      && Array.isArray(json.pizza.ingredients), token, {
      maxCaloriesPerSlice: randomInt(400, 1200),
      mustBeVegetarian: Math.random() < 0.5,
      maxNumberOfToppings: randomInt(2, 6),
      minNumberOfToppings: 2,
    });
  if (!pizza.ok) return;
  const rating = { pizza_id: pizza.json.pizza.id, stars: randomInt(1, 5) };
  request('POST', '/api/ratings', 'write_rating', 201,
    (json) => validRating(json) && json.pizza_id === rating.pizza_id && json.stars === rating.stars,
    token, rating);
}
