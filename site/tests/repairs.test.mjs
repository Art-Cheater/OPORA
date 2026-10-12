import test from 'node:test';
import assert from 'node:assert/strict';
import {
  normalize, tokens, applyFilters, distanceMeters, formatDistance,
  normalizeDistrict, districtOptions, statusOptions,
} from '../src/lib/repairs.ts';

const sample = [
  { address: 'улица Ленина, 5', status: 'Новая', district: 'Ленинский', lat: 58.6, lon: 49.65 },
  { address: 'улица Ленина, 50', status: 'В работе', district: 'Ленинский' },
  { address: 'улица Ленина, 5а', status: 'Новая', district: 'Ленинский', lat: 58.601, lon: 49.65 },
  { address: 'Ленинградская, 10в', status: 'Новая', district: 'Октябрьский', lat: 58.63, lon: 49.62 },
  { address: 'проспект Мира, 3', status: 'Новая', district: 'Первомайский' },
  { address: 'ул,Мельникова 10 по улице', status: 'В работе' },
];
const none = { query: '', district: '', status: '' };
const found = (filters, me) => applyFilters(sample, { ...none, ...filters }, me).map((r) => sample.indexOf(sample.find((s) => s.address === r.address)));

test('normalize: регистр, ё, знаки препинания', () => {
  assert.equal(normalize('Улица Ёлочная, д. 3'), 'улица елочная д 3');
});

test('tokens: служебные слова отбрасываются', () => {
  assert.deepEqual(tokens('улица Ленина, 5'), ['ленина', '5']);
  assert.deepEqual(tokens('пр-кт Мира'), ['мира']);
  assert.deepEqual(tokens('ПРОСПЕКТ МИРА'), ['мира']);
});

test('пустой запрос и запрос из служебных слов показывают всё в исходном порядке', () => {
  assert.deepEqual(found({}), [0, 1, 2, 3, 4, 5]);
  assert.deepEqual(found({ query: '   ' }), [0, 1, 2, 3, 4, 5]);
  assert.deepEqual(found({ query: 'улица' }), [0, 1, 2, 3, 4, 5]);
});

test('запрос — начало слова улицы', () => {
  assert.deepEqual(found({ query: 'ленина' }), [0, 1, 2]);
  assert.deepEqual(found({ query: 'лени' }), [0, 1, 2, 3]);
  assert.deepEqual(found({ query: 'Мельникова' }), [5]);
  assert.deepEqual(found({ query: 'пр-кт мира' }), [4]);
});

test('номер дома: 5 находит 5 и 5а, но не 50', () => {
  assert.deepEqual(found({ query: 'ленина 5' }), [0, 2]);
  assert.deepEqual(found({ query: 'улица ленина 5а' }), [2]);
  assert.deepEqual(found({ query: 'ленина 50' }), [1]);
});

test('ничего не найдено', () => {
  assert.deepEqual(found({ query: 'zzz' }), []);
});

test('улица, с которой начинается адрес, выше случайного совпадения', () => {
  const items = [{ address: 'Сад Мира, 1', status: 'Новая' }, { address: 'Мира, 2', status: 'Новая' }];
  const out = applyFilters(items, { ...none, query: 'мира' }).map((r) => r.address);
  assert.deepEqual(out, ['Мира, 2', 'Сад Мира, 1']);
});

test('фильтры района и статуса работают вместе с поиском', () => {
  assert.deepEqual(found({ district: 'Ленинский' }), [0, 1, 2]);
  assert.deepEqual(found({ status: 'В работе' }), [1, 5]);
  assert.deepEqual(found({ district: 'Ленинский', status: 'В работе' }), [1]);
  assert.deepEqual(found({ query: 'ленина', status: 'Новая' }), [0, 2]);
  assert.deepEqual(found({ district: 'Нововятский' }), []);
});

test('«Рядом»: сначала по расстоянию, заявки без точки в конце в исходном порядке', () => {
  const me = { lat: 58.6, lon: 49.65 };
  const out = applyFilters(sample, { ...none }, me);
  assert.deepEqual(out.map((r) => r.address), [
    'улица Ленина, 5', 'улица Ленина, 5а', 'Ленинградская, 10в',
    'улица Ленина, 50', 'проспект Мира, 3', 'ул,Мельникова 10 по улице',
  ]);
  assert.ok(out[0].distance < 1);
  assert.ok(out[1].distance > 100 && out[1].distance < 120);
  assert.equal(out[3].distance, undefined);
  assert.deepEqual(found({ query: 'лени' }, me), [0, 2, 3, 1]);
});

test('без позиции расстояния нет', () => {
  assert.ok(applyFilters(sample, { ...none }).every((r) => r.distance === undefined));
});

test('distanceMeters: 0,001° широты ≈ 111,2 м', () => {
  assert.ok(Math.abs(distanceMeters(58.6, 49.65, 58.601, 49.65) - 111.19) < 0.5);
  assert.equal(distanceMeters(58.6, 49.65, 58.6, 49.65), 0);
});

test('formatDistance: метры до километра, дальше километры с запятой', () => {
  assert.equal(formatDistance(300), '300 м');
  assert.equal(formatDistance(296), '300 м');
  assert.equal(formatDistance(4), '10 м');
  assert.equal(formatDistance(999), '1,0 км');
  assert.equal(formatDistance(1234), '1,2 км');
  assert.equal(formatDistance(15640), '15,6 км');
});

test('normalizeDistrict', () => {
  assert.equal(normalizeDistrict('Октябрьский район'), 'Октябрьский');
  assert.equal(normalizeDistrict('  Ленинский '), 'Ленинский');
  assert.equal(normalizeDistrict(''), undefined);
  assert.equal(normalizeDistrict(undefined), undefined);
});

test('districtOptions и statusOptions: известный порядок, остальное после', () => {
  const items = [
    { address: 'a', status: 'В работе', district: 'Октябрьский' },
    { address: 'b', status: 'Новая', district: 'Ленинский' },
    { address: 'c', status: 'Новая', district: 'Нововятский' },
    { address: 'd', status: 'Отложена', district: 'Ярославский' },
    { address: 'e', status: 'Новая' },
  ];
  assert.deepEqual(districtOptions(items), ['Ленинский', 'Октябрьский', 'Нововятский', 'Ярославский']);
  assert.deepEqual(statusOptions(items), ['Новая', 'В работе', 'Отложена']);
});
