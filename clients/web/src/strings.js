// All user-facing text of the web client lives in this file (Traditional Chinese).
// To translate: copy STRINGS, translate the values, keep the keys, and set LOCALE.
// `{name}` placeholders are filled by t(); values are always inserted as text, never as HTML.

export const LOCALE = 'zh-Hant';

const LOGOUT_WARNING = '你已登出，但伺服器暫時無法記錄，會自動重試。';

export const STRINGS = {
  // Page and common
  'app.title': 'The Seed',
  'app.noscriptHint': '這個頁面需要 JavaScript。',
  'app.loading': '連線中……',
  'app.skipToInput': '跳到行動輸入',
  'common.close': '關閉',
  'common.retry': '重試',
  'common.cancel': '取消',
  'common.send': '送出',
  'common.empty': '（沒有內容）',

  // Header
  'header.scene': '3D 場景',
  'header.support': '客服',
  'header.supportAria': '開啟客服對話',
  'header.supportUnavailable': '客服目前沒有開放',
  'header.logout': '登出',
  'header.consent': '資料使用',
  'header.consentAria': '查看或改變遊戲資料的使用選擇',
  'header.panel': '狀態與公告',
  'header.panelAria': '顯示或隱藏狀態與公告面板',
  'header.theme': '切換深色／淺色',
  'header.world': '世界 {id}',
  'header.clock': '第 {day} 日・{period}',
  'header.weather': '天氣：{weather}',
  'period.dawn': '黎明',
  'period.morning': '早晨',
  'period.noon': '正午',
  'period.afternoon': '午後',
  'period.dusk': '黃昏',
  'period.evening': '傍晚',
  'period.night': '夜晚',
  'period.midnight': '深夜',
  'weather.clear': '晴',
  'weather.sunny': '晴',
  'weather.cloud': '多雲',
  'weather.cloudy': '多雲',
  'weather.partly_cloudy': '多雲時晴',
  'weather.overcast': '陰',
  'weather.drizzle': '毛毛雨',
  'weather.rain': '雨',
  'weather.showers': '陣雨',
  'weather.storm': '暴風雨',
  'weather.thunderstorm': '雷雨',
  'weather.snow': '雪',
  'weather.sleet': '雨夾雪',
  'weather.hail': '冰雹',
  'weather.fog': '霧',
  'weather.mist': '薄霧',
  'weather.wind': '強風',
  'weather.gale': '強風',
  'weather.combo': '{period}，{weather}',
  'weather.aurora_ion_haze': '極光離子薄霧',
  'weather.brief_shower': '短暫陣雨',
  'weather.canopy_shafts': '林隙透光',
  'weather.canyon_dust': '峽谷揚塵',
  'weather.canyon_updraft_fog': '峽谷上升霧',
  'weather.clear_canyon_light': '晴，峽谷透光',
  'weather.clear_cold': '晴冷',
  'weather.clear_cold_wind': '晴，冷風',
  'weather.clear_gale': '晴，強風',
  'weather.clear_morning_mist': '晴，晨霧',
  'weather.clear_pine_light': '晴，松林透光',
  'weather.clear_sky': '晴朗',
  'weather.clear_spring': '春日晴朗',
  'weather.clear_summer': '夏日晴朗',
  'weather.cloud_sea_surge': '雲海翻湧',
  'weather.cold_fog': '冷霧',
  'weather.cold_fog_still': '冷霧凝滯',
  'weather.cold_gust': '冷冽陣風',
  'weather.condensation_drip': '凝水滴落',
  'weather.crimson_sandstorm': '赤色沙暴',
  'weather.cryo_pressure_squall': '寒流颮風',
  'weather.damp_mist': '濕霧',
  'weather.dense_fog': '濃霧',
  'weather.diamond_dust': '鑽石塵',
  'weather.dry_draft': '乾燥氣流',
  'weather.dry_thunder': '乾雷',
  'weather.dry_thunderstorm': '乾雷暴',
  'weather.dust_haze': '塵霾',
  'weather.gentle_drizzle': '細雨',
  'weather.gentle_shower': '和緩陣雨',
  'weather.glare_high_sun': '烈日當空',
  'weather.golden_dusk': '金色黃昏',
  'weather.gust_front': '陣風鋒面',
  'weather.high_altitude_mist': '高空薄霧',
  'weather.highland_thunder': '高地雷鳴',
  'weather.hot_spring_mist': '溫泉霧氣',
  'weather.lake_fog': '湖霧',
  'weather.light_rain': '小雨',
  'weather.light_snow': '小雪',
  'weather.light_snow_dust': '細雪',
  'weather.overcast_bamboo_shade': '陰，竹蔭',
  'weather.overcast_lead_grey': '鉛灰陰天',
  'weather.overcast_steel_grey': '鋼灰陰天',
  'weather.passing_clouds': '流雲',
  'weather.pollen_haze': '花粉薄霾',
  'weather.sea_breeze_cloud': '海風捲雲',
  'weather.shear_gale_front': '強風鋒面',
  'weather.spore_haze': '孢子薄霾',
  'weather.starvault_clear': '星穹晴朗',
  'weather.stratosphere_starlight': '高空星光',
  'weather.sudden_squall': '突發颮風',
  'weather.sudden_storm': '突發暴風雨',
  'weather.valley_mist': '谷間薄霧',
  'weather.warm_mist_breath': '暖霧',
  'weather.west_snow': '西風雪',

  // Login
  'login.heading': '進入世界',
  'login.lead': '用 Discord 帳號登入。只有指定 Discord 伺服器的成員可以遊玩。',
  'login.button': '以 Discord 登入',
  'login.privacy': '登入只取得你的 Discord 使用者 ID 與伺服器暱稱；不保存電子郵件、頭像或 Discord 權杖。',
  'login.error.logged_out_unsaved': LOGOUT_WARNING,
  'login.error.denied': '你在 Discord 取消了授權，所以沒有登入。想遊玩時再按一次登入即可。',
  'login.error.state_invalid': '登入流程逾時或已失效（例如在別的分頁完成了登入，或停留太久）。請重新登入。',
  'login.error.not_member': '這個 Discord 帳號不是指定伺服器的成員，無法遊玩。請先加入伺服器，或換一個帳號登入。',
  'login.error.unavailable': '登入服務暫時無法使用。請稍後再試。',
  'login.error.unknown': '登入沒有完成。請再試一次。',
  'login.expired': '登入已過期或已登出，請重新登入。',

  // Character creation
  'create.heading': '建立角色',
  'create.lead': '每位玩家一個角色，建立後暫時不能改名。',
  'create.name': '角色名稱',
  'create.nameHint': '2～24 字。可用漢字、假名、拉丁字母、數字與「々」「〆」「ー」；名字中間可用單一空格、「·」、「・」或「-」。不能用表情符號或其他符號。',
  'create.namePlaceholder': '例如：{example}',
  'create.exampleName': '艾琳',
  'create.appearance': '外觀（選填）',
  'create.appearanceHint': '最多 200 字，純文字。',
  'create.submit': '建立角色',
  'create.counter': '{count}／{max}',
  'create.name.empty': '請輸入名字。',
  'create.name.too_short': '至少 2 字。',
  'create.name.too_long': '最多 24 字。',
  'create.name.emoji': '不能用表情符號。',
  'create.name.control': '請移除控制字元。',
  'create.name.chars': '不能使用 {chars}',
  'create.name.mark': '「ﾞ」「ﾟ」只能接在能加濁點的半形片假名後面。',
  'create.name.separator': '空格、·、・、- 只能放在字與字之間，不能連用。',
  'create.name.reserved': '請換個名字。',
  'create.name.taken': '名字已有人使用，不分大小寫、全半形。',
  'create.appearance.too_long': '外觀最多 200 字。',
  'create.appearance.control': '請移除控制字元。',
  'create.done': '角色已建立。',

  // Play view
  'play.logLabel': '故事紀錄',
  'play.loadOlder': '載入更早的回合',
  'play.loadingOlder': '載入中……',
  'play.noOlder': '已經是最早的回合。',
  'play.emptyLog': '還沒有任何回合。寫下你的第一個行動吧。',
  'play.actionLabel': '你的行動',
  'play.actionPlaceholder': '描述你要做什麼。Enter 送出，Shift＋Enter 換行。',
  'play.send': '送出',
  'play.cancelTurn': '取消這個回合',
  'play.counter': '{count}／500',
  'play.youDid': '你的行動：',
  'play.narrationLabel': '敘事',
  'play.resend': '重新送出這個行動',
  'play.retrySubmit': '重試送出',

  // Opening card (first time in a zone, /me.opening)
  'opening.title': '來到「{zone}」',
  'opening.titleNoName': '新的地方',
  'opening.quests': '這裡的任務',
  'opening.noQuests': '這個區域目前沒有可以完成的任務，可以自由探索。想找任務的話，用「換區」前往下一個區域。',

  // Suggested actions (buttons that fill the action input; they never send)
  'suggest.label': '可以試試：',
  'suggest.hint': '按下建議會把文字填入行動輸入框，不會直接送出；可以修改後再送，也可以自己寫。',
  'suggest.undo': '還原原本輸入的內容',

  // Turn progress
  'turn.submitting': '送出中……',
  'turn.retrying': '稍後自動重送。',
  'turn.retrying.last_turn': '上一句還在收尾，稍後自動重送。',
  'turn.queued': '前面還有 {position} 個行動。',
  'turn.queuedZero': '排隊中……',
  'turn.running': '等待回覆……',
  'turn.slow.1': '還在寫回覆……',
  'turn.slow.2': '這次比較久，還在寫。',
  'turn.uncertain': '不確定是否送達。請先核對紀錄，避免重複執行。',
  'turn.uncertain.bare': '不確定是否送達。',
  'turn.commitUnknown': '已送達，正在核對結果。請勿重送。',
  'turn.narrating': '接收回覆中……',
  'turn.reconnecting': '重新連線中……',
  'turn.polling': '等待回覆……',
  'turn.committed': '回合完成。',
  'turn.looking': '正在核對上一次的結果……',
  'turn.corrected': '這個回合先前顯示為作廢，伺服器確認世界已經寫入，現在改為已提交。',
  'turn.correctedReceiving': '伺服器已確認這個回合提交；正在接收敘事……',
  'turn.voided': '這個回合作廢了，沒有任何改變：{reason}',
  'turn.voidedUnsure': '這個回合作廢了。{reason}',
  'turn.cancelRequested': '已要求取消。',
  'turn.resumed': '接回進行中的回合。',
  'turn.lost': '無法取得這個回合的結果。重新整理頁面後再看看。',

  // Void reasons (error.code of a voided turn)
  'void.cancelled': '已取消。',
  'void.cancelled.began': '已取消。馬上再送，也要等上一句收尾。',
  'void.queue_timeout': '排隊逾時，請重送。',
  'void.turn_timeout': '處理逾時，請重送。',
  'void.revalidation_failed': '情況已變，請重新行動。',
  'void.rule_violation': '不符合世界規則，請換個做法。',
  'void.model_unavailable': '暫時無法回覆，請稍後重送。',
  'void.server_restarted': '伺服器重新啟動，進行中的回合作廢。請重新送出。',
  'void.internal': '伺服器發生錯誤，這個回合沒有寫入世界。可以重新送出。',
  'void.checking': '結果核對中。重送相同內容會先核對，不會重複執行。',
  'void.unknown': '請稍後重試。',

  // Status panel
  'status.heading': '角色狀態',
  'status.character': '角色',
  'status.location': '所在地',
  'status.quests': '任務',
  'status.flags': '經歷',
  'status.version': '狀態版本',
  'status.none': '（無）',
  'status.refresh': '重新整理狀態',
  'status.rateRemaining': '本分鐘剩餘回合：{remaining}／{limit}',

  // Travel between zones (換區: /me.travel, POST /travel)
  'travel.heading': '換區',
  'travel.lead': '可以傳送到去過的區域、下一個開放的新區域，或標示「直達」的區域。直達不算爬塔進度。移動不算回合。',
  'travel.visited': '去過',
  'travel.new': '新區域',
  'travel.direct': '直達',
  'travel.goAria': '換區前往「{name}」（{kind}）',
  'travel.empty': '目前沒有可以前往的地方。',
  'travel.busyHint': '回合進行中不能換區。等回合結束後再試。',
  'travel.confirm': '要換區前往「{name}」嗎？',
  'travel.confirm.direct': '要直達「{name}」嗎？直達不算爬塔進度，不會開放後面的區域。',
  'travel.confirmGo': '確定前往',
  'travel.sendLater': '正在換區，到了再送出。',
  'travel.going': '傳送中……',
  'travel.done': '已抵達「{name}」。',
  'travel.error.turn_in_progress': '你有一個進行中的回合，等它結束後才能移動。',
  'travel.error.invalid_destination': '現在不能前往那裡（可前往的地方可能已經改變），清單已重新整理。',

  // Announcements
  'ann.heading': '世界公告',
  'ann.empty': '目前沒有公告。',
  'ann.kind.world_event': '世界事件',
  'ann.kind.notice': '營運公告',
  'ann.newCount': '有 {count} 則新公告。',
  'ann.highlights': '最近的世界動態',

  // Support
  // Consent to data collection (RFC-0004 §2.18): the question and the notice are the server's words
  'consent.heading': '資料使用',
  'consent.leadRequired': '開始遊玩前，請先回答下面的問題。同意或不同意都可以照常遊玩，之後也能隨時在上方的「資料使用」改變選擇。',
  'consent.withdraw': '即使還沒有角色，也可以撤回這個帳號先前的同意。要停止蒐集遊戲資料，請選「不同意」。',
  'consent.saveFailed': '資料使用選擇未確認儲存，請重新查看。',
  'consent.leadReview': '這裡可以再看一次說明，並改變你的選擇。',
  'consent.noticeLabel': '隱私說明',
  'consent.noNotice': '（伺服器沒有提供隱私說明。）',
  'consent.agree': '同意',
  'consent.decline': '不同意',
  'consent.choiceLabel': '資料使用選擇',
  'consent.current.granted': '目前同意',
  'consent.current.declined': '目前不同意',
  'consent.current.unanswered': '你還沒有回答。',
  'consent.current.reask': '說明已更新，請重新選擇。',
  'consent.changed': '說明已更新，請重新閱讀。',
  'consent.elsewhere': '說明已經更新，剛才那個回答沒有生效。你對新的說明已經回答過了，照那一次的選擇。',
  'consent.saving': '正在儲存你的選擇……',
  'consent.saved.granted': '已同意蒐集遊戲資料。',
  'consent.saved.declined': '已選擇不同意蒐集遊戲資料。',
  'consent.waiting': '請先回答遊戲資料的使用問題。',
  'consent.gone': '目前不蒐集遊戲資料。',
  'support.heading': '客服',
  'support.lead': '遊戲操作、帳號或遇到問題都可以問。客服只看得到你自己的資料與公開的世界資訊。',
  'support.askMe': '不知道要做什麼時，可以問我。',
  'support.inputLabel': '要對客服說的話',
  'support.placeholder': '輸入訊息。Enter 送出，Shift＋Enter 換行。',
  'support.you': '你',
  'support.agent': '客服',
  'support.pending': '回覆中……',
  'support.failed': '回覆失敗：{reason}',
  'support.empty': '還沒有對話。',
  'support.unavailable': '客服目前沒有開放。',
  'support.text.empty': '請輸入訊息。',
  'support.text.too_long': '訊息最多 1000 字。',
  'support.text.control': '請移除控制字元。',

  // Action validation
  'action.empty': '請輸入內容。',
  'action.too_long': '行動最多 500 字。',
  'action.too_many_lines': '行動最多 5 行。',
  'action.control': '請移除控制字元。',

  // HTTP / API errors (error.code)
  'error.bad_request': '格式有誤，請重試。',
  'error.unauthenticated': '登入已失效，請重新登入。',
  'error.not_member': '請用指定 Discord 伺服器的成員帳號登入。',
  'error.csrf_failed': '安全檢查失敗，請重新載入。',
  'error.not_found': '找不到內容。',
  'error.no_character': '請先建立角色。',
  'error.turn_not_found': '找不到這個行動。',
  'error.message_not_found': '找不到這則客服訊息（可能已過期）。',
  'error.method_not_allowed': '不支援這個操作。',
  'error.not_acceptable': '格式不支援。',
  'error.character_exists': '你已經有角色了。',
  'error.name_taken': '這個名稱已經有人使用。',
  'error.turn_in_progress': '請等上一個行動結束。',
  'error.view_changed': '登入狀態已變，操作未執行。請重試。',
  'error.view_changed.unsure': '登入狀態已變。',
  'error.view_unchecked': '已送達，暫時查不到結果。',
  'error.zone_changed': '已換區，未送出。',
  'error.retry_expired.unsure': '已超過重送期限，未再送出。',
  'error.retry_expired': '已超過重送期限，未再送出。請先核對紀錄。',
  'error.zone_changed.unsure': '已換區，未重送。',
  'error.signed_out': '登入已失效。',
  'error.not_ready': '暫時無法送出。',
  'error.idempotency_conflict': '送出內容不符，請重新送出。',
  'error.turn_already_committed': '已完成，無法取消。',
  'error.turn_finished': '行動已結束。',
  'error.commit_unknown': '結果核對中，暫時無法取消。',
  'error.message_in_progress': '上一則訊息還在等回覆，請等回覆後再送。',
  'error.length_required': '格式有誤，請重試。',
  'error.payload_too_large': '內容過長，請縮短。',
  'error.unsupported_media_type': '格式不支援。',
  'error.invalid_name': '名字格式不符，請修改。',
  'error.invalid_action': '行動格式不符，請修改。',
  'error.invalid_message': '訊息為空或太長。',
  'error.invalid_destination': '目前無法前往。',
  'error.rate_limited_minute': '{seconds} 秒後再送。',
  'error.rate_limited_daily': '今日行動額度用完，{seconds} 秒後重置。',
  'error.rate_limited': '{seconds} 秒後再試。',
  'error.rate_limited_auth': '登入次數過多，請稍後再試。',
  'error.too_many_streams': '同時開啟的連線太多（可能開了太多分頁）。',
  'error.internal': '伺服器異常。',
  'error.zone_busy': '本區忙碌，{seconds} 秒後再試。',
  'error.logged_out_unsaved': LOGOUT_WARNING,
  'error.server_busy': '伺服器忙碌，請稍後再試。',
  'error.server_busy.retry': '伺服器忙碌，{seconds} 秒後再試。',
  'error.last_turn': '上一句還在收尾，請稍後重送。',
  'error.world_full': '這個世界的人數已滿，暫時不能建立新角色。',
  'error.world_paused': '維護中，暫時無法行動或換區。',
  'error.support_unavailable': '客服目前沒有開放。',
  'error.delete_incomplete': '刪除沒有完成，有一部分內容還沒刪掉。請稍後再試一次；一直沒有完成時請通知營運者。',
  'error.consent_changed': '說明已更新，選擇未儲存。請重新選擇。',
  'error.consent_incomplete': '撤回失敗，原選擇不變。請重試。',
  'error.later': '請稍後再試。',
  'error.network': '無法連線，請重試。',
  'error.unknown': '操作失敗，請稍後重試。',
  'error.requestId': '（錯誤編號 {id}）',
};

/**
 * Look up a string and fill `{name}` placeholders. Unknown keys return the key itself, so a missing
 * translation is visible instead of silently empty.
 */
export function t(key, vars = {}, table = STRINGS) {
  const raw = Object.prototype.hasOwnProperty.call(table, key) ? table[key] : key;
  return raw.replace(/\{(\w+)\}/g, (whole, name) =>
    Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : whole);
}

/** True when the table has the key (used to fall back for unknown server codes). */
export function has(key, table = STRINGS) {
  return Object.prototype.hasOwnProperty.call(table, key);
}

// Weather ids come from a world pack's `weather_cycle` (free text). Common ids, and compounds of a time of day and a
// weather such as `evening_cloud`, are shown in Chinese; anything else is shown exactly as the server sent it.
const WEATHER_WORDS = {
  clear: 'weather.clear', sunny: 'weather.sunny', fair: 'weather.clear',
  cloud: 'weather.cloud', cloudy: 'weather.cloudy', overcast: 'weather.overcast',
  drizzle: 'weather.drizzle', rain: 'weather.rain', rainy: 'weather.rain',
  shower: 'weather.showers', showers: 'weather.showers',
  snow: 'weather.snow', snowy: 'weather.snow', sleet: 'weather.sleet', hail: 'weather.hail', hailstorm: 'weather.hail',
  fog: 'weather.fog', foggy: 'weather.fog', mist: 'weather.mist', misty: 'weather.mist',
  wind: 'weather.wind', windy: 'weather.wind', gale: 'weather.gale',
  storm: 'weather.storm', stormy: 'weather.storm', thunderstorm: 'weather.thunderstorm', thunder: 'weather.thunderstorm',
};
const WEATHER_PERIODS = {
  dawn: 'period.dawn', morning: 'period.morning', noon: 'period.noon', afternoon: 'period.afternoon',
  dusk: 'period.dusk', evening: 'period.evening', night: 'period.night', midnight: 'period.midnight',
};

/**
 * A weather id as players read it: an exact `weather.<id>` string when there is one, else a known single word or a
 * time-of-day + weather compound (`evening_cloud` → 「傍晚，多雲」, in that order whichever way round it is written),
 * else the id itself.
 */
export function weatherText(id, table = STRINGS) {
  if (typeof id !== 'string' || id === '') return '';
  if (has(`weather.${id}`, table)) return t(`weather.${id}`, {}, table);
  const parts = id.toLowerCase().split(/[_\-]+/).filter(Boolean);
  const periods = [];
  const words = [];
  for (const part of parts) {
    const period = WEATHER_PERIODS[part];
    const word = WEATHER_WORDS[part];
    if (period && has(period, table)) periods.push(t(period, {}, table));
    else if (word && has(word, table)) words.push(t(word, {}, table));
    else return id;                                 // not a word we know: the id as it came
  }
  if (!words.length || periods.length > 1 || (periods.length && parts.length < 2)) return id;
  const weather = words.join('');
  return periods.length ? t('weather.combo', { period: periods[0], weather }, table) : weather;
}

/** What an unfinished turn waits for: `phase`, `position`, `attempt`, `retryCode`, `connection`, `commitUnknown`, `slow` of it. */
export function progressText(p) {
  if (p.commitUnknown) return t('turn.commitUnknown');
  if (p.phase === 'submitting') {
    if (p.attempt <= 1) return t('turn.submitting');
    return t(has(`turn.retrying.${p.retryCode}`) ? `turn.retrying.${p.retryCode}` : 'turn.retrying');
  }
  if (p.connection === 'reconnecting') return t('turn.reconnecting');        // (whether it is still written is not known then)
  if (p.slow) return t(`turn.slow.${p.slow}`);
  if (p.connection === 'polling') return t('turn.polling');
  if (p.phase === 'queued') return p.position > 0 ? t('turn.queued', { position: p.position }) : t('turn.queuedZero');
  if (p.phase === 'narrating') return t('turn.narrating');
  return p.phase === 'running' ? t('turn.running') : '';
}
