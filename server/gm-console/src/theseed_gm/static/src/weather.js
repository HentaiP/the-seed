// A weather id in words: the table of the player's web client (clients/web/src/strings.js), kept the same. An id that is
// not in it is read by its parts (a time of day and a weather), and one with a part nobody knows is shown as it is.

const PERIODS = {
  dawn: '黎明', morning: '早晨', noon: '正午', afternoon: '午後', dusk: '黃昏', evening: '傍晚', night: '夜晚', midnight: '深夜',
};

const WEATHER = {
  clear: '晴', sunny: '晴', cloud: '多雲', cloudy: '多雲', partly_cloudy: '多雲時晴', overcast: '陰', drizzle: '毛毛雨',
  rain: '雨', showers: '陣雨', storm: '暴風雨', thunderstorm: '雷雨', snow: '雪', sleet: '雨夾雪', hail: '冰雹', fog: '霧',
  mist: '薄霧', wind: '強風', gale: '強風', aurora_ion_haze: '極光離子薄霧', brief_shower: '短暫陣雨', canopy_shafts: '林隙透光',
  canyon_dust: '峽谷揚塵', canyon_updraft_fog: '峽谷上升霧', clear_canyon_light: '晴，峽谷透光', clear_cold: '晴冷',
  clear_cold_wind: '晴，冷風', clear_gale: '晴，強風', clear_morning_mist: '晴，晨霧', clear_pine_light: '晴，松林透光',
  clear_sky: '晴朗', clear_spring: '春日晴朗', clear_summer: '夏日晴朗', cloud_sea_surge: '雲海翻湧', cold_fog: '冷霧',
  cold_fog_still: '冷霧凝滯', cold_gust: '冷冽陣風', condensation_drip: '凝水滴落', crimson_sandstorm: '赤色沙暴',
  cryo_pressure_squall: '寒流颮風', damp_mist: '濕霧', dense_fog: '濃霧', diamond_dust: '鑽石塵', dry_draft: '乾燥氣流',
  dry_thunder: '乾雷', dry_thunderstorm: '乾雷暴', dust_haze: '塵霾', gentle_drizzle: '細雨', gentle_shower: '和緩陣雨',
  glare_high_sun: '烈日當空', golden_dusk: '金色黃昏', gust_front: '陣風鋒面', high_altitude_mist: '高空薄霧',
  highland_thunder: '高地雷鳴', hot_spring_mist: '溫泉霧氣', lake_fog: '湖霧', light_rain: '小雨', light_snow: '小雪',
  light_snow_dust: '細雪', overcast_bamboo_shade: '陰，竹蔭', overcast_lead_grey: '鉛灰陰天', overcast_steel_grey: '鋼灰陰天',
  passing_clouds: '流雲', pollen_haze: '花粉薄霾', sea_breeze_cloud: '海風捲雲', shear_gale_front: '強風鋒面',
  spore_haze: '孢子薄霾', starvault_clear: '星穹晴朗', stratosphere_starlight: '高空星光', sudden_squall: '突發颮風',
  sudden_storm: '突發暴風雨', valley_mist: '谷間薄霧', warm_mist_breath: '暖霧', west_snow: '西風雪',
};

const WORDS = {
  clear: 'clear', sunny: 'sunny', fair: 'clear', cloud: 'cloud', cloudy: 'cloudy', overcast: 'overcast',
  drizzle: 'drizzle', rain: 'rain', rainy: 'rain', shower: 'showers', showers: 'showers', snow: 'snow',
  snowy: 'snow', sleet: 'sleet', hail: 'hail', hailstorm: 'hail', fog: 'fog', foggy: 'fog', mist: 'mist',
  misty: 'mist', wind: 'wind', windy: 'wind', gale: 'gale', storm: 'storm', stormy: 'storm',
  thunderstorm: 'thunderstorm', thunder: 'thunderstorm',
};

const own = (table, key) => (Object.hasOwn(table, key) ? table[key] : null);

export function weatherText(id) {
  if (typeof id !== 'string' || id === '') return '—';
  const whole = own(WEATHER, id);
  if (whole) return whole;
  const parts = id.toLowerCase().split(/[_-]+/).filter(Boolean);
  const periods = [];
  const words = [];
  for (const part of parts) {
    const period = own(PERIODS, part);
    const word = own(WORDS, part);
    if (period) periods.push(period);
    else if (word) words.push(WEATHER[word]);
    else return id;
  }
  if (words.length === 0 || periods.length > 1) return id;
  return periods.length ? `${periods[0]}，${words.join('')}` : words.join('');
}
