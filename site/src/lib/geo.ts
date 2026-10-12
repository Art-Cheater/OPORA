// Геопозиция по нажатию кнопки. Координаты не сохраняются и никуда не отправляются.

export interface Position {
  lat: number;
  lon: number;
}

/** Код причины лежит в message ошибки: denied | timeout | unavailable. */
export function getPosition(): Promise<Position> {
  return new Promise((resolve, reject) => {
    if (!('geolocation' in navigator)) {
      reject(new Error('unavailable'));
      return;
    }
    navigator.geolocation.getCurrentPosition(
      (p) => resolve({ lat: p.coords.latitude, lon: p.coords.longitude }),
      (e) => reject(new Error(e.code === 1 ? 'denied' : e.code === 3 ? 'timeout' : 'unavailable')),
      { enableHighAccuracy: false, timeout: 10000, maximumAge: 60000 },
    );
  });
}

export function geoMessage(error: unknown): string {
  const code = error instanceof Error ? error.message : '';
  if (code === 'denied') return 'Доступ к местоположению закрыт. Разрешите его в настройках браузера или введите улицу.';
  return 'Не получилось определить, где вы. Введите улицу.';
}
