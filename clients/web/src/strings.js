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
  'app.skipToInput': '跳到行動欄',
  'common.close': '關閉',
  'common.retry': '重試',
  'common.cancel': '取消',
  'common.send': '送出',
  'common.empty': '（沒有內容）',

  // Header
  'header.scene': '3D 場景',
  'header.support': '客服',
  'header.supportAria': '客服對話',
  'header.supportUnavailable': '客服未開放',
  'header.logout': '登出',
  'header.consent': '資料使用',
  'header.consentAria': '查看或改變遊戲資料的使用選擇',
  'header.panel': '狀態與公告',
  'header.panelAria': '切換狀態與公告',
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
  'ahead.dark': '約 {time}後天黑',
  'ahead.light': '約 {time}後天亮',
  'ahead.next': '約 {time}後{period}',
  'ahead.minutes': '{n} 分鐘',
  'ahead.hours': '{h} 小時',
  'ahead.both': '{h} 小時 {n} 分鐘',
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
  'login.lead': '限指定 Discord 伺服器成員。',
  'login.button': 'Discord 登入',
  'login.privacy': '登入只取得你的 Discord 使用者 ID 與伺服器暱稱；不保存電子郵件、頭像或 Discord 權杖。',
  'login.error.logged_out_unsaved': LOGOUT_WARNING,
  'login.error.denied': '你在 Discord 取消了授權，所以沒有登入。想遊玩時再按一次登入即可。',
  'login.error.state_invalid': '登入逾時或失效，請重新登入。',
  'login.error.not_member': '請加入指定的 Discord 伺服器或換帳號登入。',
  'login.error.unavailable': '登入服務中斷，請稍後重試。',
  'login.error.unknown': '登入失敗，請重試。',
  'login.expired': '登入失效，請重新登入。',

  // Character creation
  'create.heading': '建立角色',
  'create.lead': '每人限一個角色，暫不能改名。',
  'create.name': '角色名稱',
  'create.nameHint': '2～24 字：漢字、假名、拉丁字母、數字、々〆ー。',
  'create.separators': '字間限單一空格、·、・或 -。',
  'create.symbols': '不可用表情符號等其他符號。',
  'create.namePlaceholder': '例如：{example}',
  'create.exampleName': '艾琳',
  'create.appearance': '外觀（選填）',
  'create.appearanceHint': '純文字，最多 200 字。',
  'create.submit': '建立角色',
  'create.counter': '{count}／{max}',
  'create.name.empty': '請輸入角色名稱。',
  'create.name.too_short': '至少 2 字。',
  'create.name.too_long': '最多 24 字。',
  'create.name.emoji': '請移除表情符號。',
  'create.name.control': '請移除控制字元。',
  'create.name.chars': '請移除 {chars}',
  'create.name.separator': '空格、·、・、- 限用於字間，不可連用。',
  'create.name.reserved': '請換個角色名稱。',
  'create.name.taken': '名稱已有人用，不分大小寫、全半形。',
  'create.name.mark': '「ﾞ」「ﾟ」只能接在能加濁點的半形片假名後面。',
  'create.appearance.too_long': '外觀最多 200 字。',
  'create.appearance.control': '請移除控制字元。',
  'create.done': '角色已建立。',

  // Play view
  'play.logLabel': '故事紀錄',
  'play.loadOlder': '更早的回合',
  'play.loadingOlder': '載入中……',
  'play.noOlder': '已經是最早的回合。',
  'play.ai': '故事與人物由 AI 生成，可能有誤。',
  'play.actionLabel': '你的行動',
  'play.actionPlaceholder': '描述你要做什麼。Enter 送出，Shift＋Enter 換行。',
  'play.send': '送出',
  'play.cancelTurn': '取消回合',
  'play.counter': '{count}／500',
  'play.youDid': '你的行動：',
  'play.narrationLabel': '敘事',
  'play.resend': '重送行動',
  'play.check': '核對紀錄',
  'play.retrySubmit': '重試',
  'play.putBack': '放回輸入框',

  // Opening card (first time in a zone, /me.opening)
  'opening.title': '來到「{zone}」',
  'opening.titleNoName': '新區域',
  'opening.quests': '本區任務',
  'opening.noQuests': '本區無可完成的任務。請用「換區」找任務。',

  // Suggested actions (buttons that fill the action input; they never send)
  'suggest.label': '建議行動',
  'suggest.hint': '點選只會填入，可修改後送出。',
  'suggest.undo': '還原輸入',

  // Turn progress
  'turn.submitting': '送出中……',
  'turn.retrying.checking': '送達未確認，正在核對紀錄。',
  'error.checking': '結果未確認，正在核對紀錄。',
  'turn.retrying': '稍後自動重送。',
  'turn.retrying.last_turn': '上一回合收尾中，稍後自動重送。',
  'turn.retrying.full': '忙碌中，稍後自動重送。',
  'turn.retrying.maintenance': '維護中，稍後自動重送。',
  'turn.queued': '前面還有 {position} 個行動。',
  'turn.queuedZero': '排隊中……',
  'turn.queued.in': '前面還有 {position} 個行動，約 {time}。',
  'turn.queuedZero.in': '排隊中，約 {time}。',
  'turn.queued.late': '前面還有 {position} 個行動，比預期久。',
  'turn.queuedZero.late': '排隊中，比預期久。',
  'turn.in.seconds': '{n} 秒',
  'turn.in.minutes': '{n} 分鐘',
  'turn.running': '等待回覆……',
  'turn.held': '現在人多，正在排隊。',
  'turn.slow.1': '還在寫回覆……',
  'turn.slow.2': '這次比較久，還在寫。',
  'turn.uncertain': '送達未確認。請先核對紀錄，避免重複執行。',
  'turn.uncertain.bare': '送達未確認。',
  'turn.commitUnknown': '已送達，核對中。請勿重送。',
  'turn.narrating': '接收回覆中……',
  'turn.reconnecting': '重新連線中……',
  'turn.polling': '等待回覆……',
  'turn.committed': '回合完成。',
  'turn.looking': '核對上次結果中……',
  'turn.corrected': '更正：先前顯示作廢的回合已生效。',
  'turn.correctedReceiving': '更正：回合已生效，接收敘事中……',
  'turn.unconfirmed': '這步未生效，請重做。',
  'turn.voided': '回合未生效：{reason}',
  'turn.voidedUnsure': '這個回合作廢了。{reason}',
  'turn.cancelRequested': '已要求取消。',
  'turn.resumed': '已接回進行中的回合。',
  'turn.lost': '查不到回合結果，請重新整理。',

  // Void reasons (error.code of a voided turn)
  'void.cancelled': '已取消。',
  'void.queue_timeout': '排隊逾時，請重送。',
  'void.turn_timeout': '處理逾時，請重送。',
  'void.revalidation_failed': '狀況已變，請重新行動。',
  'void.rule_violation': '不符規則，請換個做法。',
  'void.model_unavailable': '暫時無法回覆，請稍後重送。',
  'void.provider_busy': '現在人多，這句沒有送出去，請再送一次。',
  'void.provider_busy.unfinished': '現在人多，這句沒有寫完，請再送一次。',
  'void.server_restarted': '伺服器重新啟動，進行中的回合作廢。請重新送出。',
  'void.internal': '伺服器發生錯誤，這個回合沒有寫入世界。可以重新送出。',
  'void.checking': '結果未確認，請先核對紀錄。',
  'void.unknown': '請稍後重試。',

  // Status panel
  'status.heading': '角色狀態',
  'status.character': '角色',
  'status.location': '所在地',
  'status.quests': '任務',
  'status.flags': '經歷',
  'status.version': '狀態版本',
  'status.none': '（無）',
  'status.refresh': '更新狀態',
  'status.rateRemaining': '本分鐘可用回合 {remaining}／{limit}',

  // Travel between zones (換區: /me.travel, POST /travel)
  'bag.heading': '背包',
  'bag.empty': '背包是空的。',
  'bag.gave': '交出 {what}',
  'bag.got': '拿到 {what}',
  'bag.left': '背包已滿，未拿到 {what}。',
  'bag.nothing': '未成交，背包不變。',
  'bag.madeUp': '已補發任務用品：{what}。',

  'travel.heading': '換區',
  'travel.lead': '換區不算回合。',
  'travel.destinations': '可去已到訪區、下一個開放區或直達區。',
  'travel.progress': '直達不算爬塔進度。',
  'travel.near': '附近',
  'travel.far': '遠處（{count}）',
  'travel.visited': '去過',
  'travel.new': '新區域',
  'travel.direct': '直達',
  'travel.goAria': '前往「{name}」（{kind}）',
  'travel.empty': '目前沒有可以前往的地方。',
  'travel.busyHint': '回合結束後才能換區。',
  'travel.confirm': '前往「{name}」？',
  'travel.confirm.direct': '直達「{name}」？\n不算爬塔進度，也不會開放後續區域。',
  'travel.confirmGo': '前往',
  'travel.sendLater': '換區後再送出。',
  'travel.going': '換區中……',
  'travel.done': '已到「{name}」。',
  'travel.error.turn_in_progress': '回合結束後才能換區。',
  'travel.error.invalid_destination': '無法前往，請從更新後的清單重選。',

  // Announcements
  'ann.heading': '世界公告',
  'ann.empty': '暫無公告。',
  'ann.kind.world_event': '世界事件',
  'ann.kind.notice': '營運公告',
  'ann.newCount': '{count} 則新公告。',
  'ann.highlights': '近期世界動態',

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
  'support.ai': 'AI 客服可能答錯。',
  'support.lead': '遊戲操作、帳號或遇到問題都可以問。客服只看得到你自己的資料與公開的世界資訊。',
  'support.askMe': '不知道要做什麼時，可以問我。',
  'support.inputLabel': '客服訊息',
  'support.placeholder': 'Enter 送出，Shift＋Enter 換行。',
  'support.you': '你',
  'support.agent': '客服',
  'support.pending': '回覆中……',
  'support.failed': '回覆失敗：{reason}',
  'support.empty': '尚無對話。',
  'support.unavailable': '客服未開放。',
  'support.text.empty': '請輸入訊息。',
  'support.text.too_long': '訊息最多 1000 字。',
  'support.text.control': '請移除控制字元。',

  // Action validation
  'action.empty': '請輸入行動。',
  'action.too_long': '行動最多 500 字。',
  'action.too_many_lines': '行動最多 5 行。',
  'action.control': '請移除控制字元。',

  // HTTP / API errors (error.code)
  'error.bad_request': '格式有誤，請重試。',
  'error.unauthenticated': '登入失效，請重新登入。',
  'error.not_member': '請用指定 Discord 伺服器的成員帳號登入。',
  'error.csrf_failed': '安全檢查失敗，請重新載入。',
  'error.not_found': '找不到內容。',
  'error.no_character': '請先建立角色。',
  'error.turn_not_found': '找不到回合。',
  'error.message_not_found': '找不到這則客服訊息。',
  'error.method_not_allowed': '不支援此操作。',
  'error.not_acceptable': '格式不支援。',
  'error.character_exists': '已有角色。',
  'error.name_taken': '名稱已有人用，請換一個。',
  'error.turn_in_progress': '請等上一個行動結束。',
  'error.view_changed': '登入已變更，未執行。請重試。',
  'error.view_changed.unsure': '登入已變更。',
  'error.view_unchecked': '已送達，查不到結果。',
  'error.zone_changed': '已換區，未送出。',
  'error.retry_expired.unsure': '已超過重送期限，未再送出。',
  'error.retry_expired': '已超過重送期限，未再送出。請先核對紀錄。',
  'error.zone_changed.unsure': '已換區，未重送。',
  'error.signed_out': '登入失效。',
  'error.not_ready': '暫時無法送出。',
  'error.idempotency_conflict': '內容不符，請重新送出。',
  'error.turn_gone': '已處理，紀錄已清除。',
  'error.turn_already_committed': '已完成，無法取消。',
  'error.turn_finished': '行動已結束。',
  'error.commit_unknown': '核對中，無法取消。',
  'error.message_in_progress': '請等回覆後再送。',
  'error.length_required': '格式有誤，請重試。',
  'error.payload_too_large': '內容過長，請縮短。',
  'error.unsupported_media_type': '格式不支援。',
  'error.invalid_name': '名稱格式有誤，請修改。',
  'error.invalid_action': '行動格式有誤，請修改。',
  'error.fight_move': '一次說一件事就好，請再選一招。',
  'error.fight_unhurt': '血量已滿。',
  'error.fight_no_drink': '沒有這種藥水。',
  'error.fight_drink_wait': '再等幾回合才能喝。',
  'error.in_fight': '換區前請打完或輸入「逃跑」。',
  'error.invalid_message': '訊息為空或太長。',
  'error.invalid_destination': '暫時無法前往。',
  'error.rate_limited_minute': '{seconds} 秒後再送。',
  'error.rate_limited_daily': '今日行動已用完，{seconds} 秒後重置。',
  'error.rate_limited': '{seconds} 秒後再試。',
  'error.rate_limited_auth': '登入過多次，請稍後重試。',
  'error.too_many_streams': '連線過多，請關閉其他分頁再試。',
  'error.internal': '伺服器異常。',
  'error.zone_busy': '本區忙碌，{seconds} 秒後重試。',
  'error.server_busy': '伺服器忙碌，請稍後重試。',
  'error.server_busy.retry': '伺服器忙碌，{seconds} 秒後重試。',
  'error.last_turn': '上一回合收尾中，請稍後重送。',
  'error.maintenance': '維護中，請稍後重試。',
  'error.stopped': '已取消。',
  'error.stopped.unsure': '已停止重送。',
  'error.late': '等待逾時，已停止重送。',
  'error.aged': '上次結果不明，可能已生效。\n再按送出只查詢紀錄，不會重送。',
  'support.uncertain': '訊息可能已送達。請先核對紀錄，修改文字再送會算新訊息。',
  'support.aged': '上次訊息可能已送達。這次未送出，再送會算新訊息。',
  'error.known': '先前已送達，未重複執行。',
  'error.world_paused': '維護中，無法行動或換區。',
  'error.support_unavailable': '客服未開放。',
  'error.logged_out_unsaved': LOGOUT_WARNING,
  'error.world_full': '這個世界的人數已滿，暫時不能建立新角色。',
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
/** Under which key it is said why a turn was voided (its `error`): a text that was asked for and not finished was sent (RFC-0004 §2.6). */
export const voidKey = (error) => `void.${error?.code}${error?.code === 'provider_busy' && error.details?.unfinished === true ? '.unfinished' : ''}`;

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

/** The hours with no daylight, of those that have words. */
const DARK = new Set(['night', 'midnight']);

/** Minutes as one says them: to the minute within an hour, then to five. */
function spell(minutes, table) {
  if (minutes < 60) return t('ahead.minutes', { n: minutes }, table);
  const all = Math.round(minutes / 5) * 5;
  const h = Math.floor(all / 60);
  const n = all % 60;
  return n ? t('ahead.both', { h, n }, table) : t('ahead.hours', { h }, table);
}

/**
 * How long it is until dark, or in the dark until light (`here` of `GET /world`): of a zone that names its hours otherwise,
 * until the next one that has a word. '' when the server does not say (an older one, or a clock that stands still).
 */
export function aheadText(here, table = STRINGS) {
  const known = (id) => typeof id === 'string' && has(`period.${id}`, table);
  const ahead = (Array.isArray(here?.ahead) ? here.ahead : []).filter((x) => known(x?.period) && Number.isSafeInteger(x.minutes) && x.minutes > 0);
  if (known(here?.period)) {
    const dark = DARK.has(here.period);
    const turn = ahead.find((x) => DARK.has(x.period) !== dark);
    if (turn) return t(dark ? 'ahead.light' : 'ahead.dark', { time: spell(turn.minutes, table) }, table);
  }
  return ahead.length ? t('ahead.next', { time: spell(ahead[0].minutes, table), period: t(`period.${ahead[0].period}`, {}, table) }, table) : '';
}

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

/** What changed hands in a turn (`readTrade`), in one sentence, or that nothing did; and what there was no room for. */
export function tradeText({ gave, got, left, none, madeUp }) {
  if (madeUp) return [t('bag.madeUp', { what: madeUp }), gave || got || left || none ? tradeText({ gave, got, left, none }) : ''].join('');
  if (left) return [gave || got ? tradeText({ gave, got }) : '', t('bag.left', { what: left })].join('');
  return none ? t('bag.nothing') : `${[gave && t('bag.gave', { what: gave }), got && t('bag.got', { what: got })].filter(Boolean).join('，')}。`;
}

/** How long a queued turn waits: how many are before it and, when the server says it, about how long until it begins (`startsIn`, seconds), or
    that this time is over (`startsLate`). */
function queuedText({ position, startsIn, startsLate }) {
  const key = position > 0 ? 'turn.queued' : 'turn.queuedZero';
  if (startsLate) return t(`${key}.late`, { position });
  if (!(startsIn > 0)) return t(key, { position });
  const time = startsIn < 90 ? t('turn.in.seconds', { n: startsIn }) : t('turn.in.minutes', { n: Math.ceil(startsIn / 60) });
  return t(`${key}.in`, { position, time });
}

/** What an unfinished turn waits for: `phase`, `position`, `startsIn`, `startsLate`, `attempt`, `retryCode`, `connection`, `commitUnknown`, `held`, `slow` of it. */
export function progressText(p) {
  if (p.commitUnknown) return t('turn.commitUnknown');
  if (p.phase === 'submitting') {
    if (p.attempt <= 1) return t('turn.submitting');
    return t(has(`turn.retrying.${p.retryCode}`) ? `turn.retrying.${p.retryCode}` : 'turn.retrying');
  }
  if (p.connection === 'reconnecting') return t('turn.reconnecting');        // (whether it is still written is not known then)
  if (p.held) return t('turn.held');
  if (p.slow) return t(`turn.slow.${p.slow}`);
  if (p.phase === 'queued') return queuedText(p);                            // (also for a page without a stream, that asks)
  if (p.connection === 'polling') return t('turn.polling');
  if (p.phase === 'narrating') return t('turn.narrating');
  return p.phase === 'running' ? t('turn.running') : '';
}
