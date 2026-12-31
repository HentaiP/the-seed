// Words for the codes the console's server and the play API use. A code without words is shown as it is.

export const VOID = {
  format: '敘事格式不符', plan_format: '規劃格式不符', flag: '旗標不成立', cast: '人物不該登場', plan_cast: '規劃的人物不該登場',
  other_player: '提到其他玩家的名字（以前的版本，現在不會再有）', magic: '沒有魔法的世界寫了魔法', repeat: '和上一回合重複', left_out: '漏了必須在場的人物',
  commit: '提交前檢查沒過', rule_violation: '違反規則', turn_timeout: '執行逾時', queue_timeout: '排隊逾時',
  model_unavailable: '模型服務沒有回應', provider_busy: '模型服務一時不收更多', revalidation_failed: '提交時世界已改變', cancelled: '玩家取消',
  server_restarted: '伺服器重啟', internal: '內部錯誤', unknown: '沒有記下原因',
};

export function voidReason(code) {
  if (VOID[code]) return `${VOID[code]}（${code}）`;
  for (const start of ['plan_format', 'format']) if (code.startsWith(`${start}_`)) return `${VOID[start]}（${code}）`;
  return code.startsWith('bad_output_') ? `敘事輸出不能用（${code}）` : code;
}

export const TURN = { queued: '排隊中', running: '進行中', committed: '已提交', voided: '作廢' };

export const HEALTH = {
  ok: ['正常', 'ok'], fail: ['世界包檢查沒過', 'bad'], slow: ['回應很慢', 'bad'], down: ['連不上', 'bad'], odd: ['回應不像這個伺服器', 'bad'],
};

export const STATE = { missing: '找不到檔案', damaged: '檔案損毀', unreadable: '讀不到檔案', off: '沒有設定', loading: '讀取中' };

export const CONSENT = {
  granted: '同意', declined: '不同意', unanswered: '未回答', off: '沒有詢問', granted_before: '同意（版本未知）', declined_before: '不同意（版本未知）',
};

export const ACTION = {
  pause: '暫停新回合', resume: '恢復新回合', notice: '發公告', 'event-stop': '停止事件', move: '移區', 'revoke-sessions': '登出所有裝置',
  reset: '重置角色', 'delete-actions': '刪除行動資料', 'view-content': '查看內容', 'view-discord': '顯示 Discord ID',
};

export const RESULT = {
  waiting: '等待伺服器', done: '完成', refused: '伺服器拒絕', incomplete: '沒有完成', unknown: '結果未知', not_sent: '沒有送出', cancelled: '已取消',
};

/** What the service manager's limits do not keep the console from. */
export const UNCONFINED = {
  data_writable: '後台寫得進伺服器的資料目錄', secrets_readable: '後台讀得到伺服器的祕密檔',
  secrets_missing: '伺服器的祕密目錄還沒建立，無法確認有沒有擋住（先啟動一次伺服器，再啟動後台）',
  secrets_unknown: '無法確認後台讀不讀得到伺服器的祕密目錄', unknown: '這個系統無法確認',
};

export const WHEN = { peak: '尖峰', off: '離峰' };

const USE = { plan: '規劃', narration: '敘事', support: '客服', decision: '決策', embedding: '嵌入', other: '其他' };
const AGAIN = { plan: '重做規劃', narration: '重寫敘事', support: '客服重問' };
export const usageName = (x) => (x.again && AGAIN[x.use]) || USE[x.use] || x.use;

// Why something was not done: the console's own codes, then those of the server's answers.
export const ERROR = {
  refresh_failed: '無法更新權杖，請重新載入頁面後再試。',
  bad_request: '請求的格式不對。', not_found: '找不到。', csrf: '頁面放太久了，已重新取得權杖，請再按一次。',
  method_not_allowed: '不支援這個操作。', too_large: '內容太長。', internal: '後台發生錯誤，請看後台的日誌。', stopping: '後台正在停止。',
  audit_unavailable: '稽核紀錄寫不進去，所以沒有執行。請先檢查後台目錄的磁碟空間與權限。',
  players_unreadable: '玩家資料現在讀不到，所以沒有執行。', world_unreadable: '世界存檔現在讀不到，所以沒有執行。',
  reason_needed: '請填理由（2～200 字，單行）。', reason_names_player: '理由會寫進稽核紀錄，請不要寫角色名。',
  bad_notice: '公告是 1～1000 字的單行文字。', no_such_zone: '沒有這個區域。', confirm_mismatch: '輸入的名字不符。',
  op_conflict: '這個動作編號已經用在別的內容上，請重新開啟對話框。',
  op_expired: '這個對話框開太久了，請關掉重新開啟。',
  removal_in_progress: '另一個重置或刪除還在進行。伺服器一次只做一個，請等它結束。',
  server_down: '現在連不上伺服器，所以沒有送出。重置與刪除不能排隊等伺服器啟動，請等它恢復再做。',
  server_slow: '伺服器沒有在 8 秒內回答，不確定它還在不在，所以沒有送出。請等它恢復再做重置或刪除。',
  server_not_taking: '伺服器有回應，但沒有在接收營運指令（正在啟動或停止、沒有開遊玩功能，或版本比後台舊），所以沒有送出。',
  character_changed: '這位玩家的角色已經和你看到的不同（被重置、重新建立，或剛建立），所以沒有執行。請關掉對話框、重新整理頁面，確認是誰再做。',
  event_changed: '你看到的那件事已經結束，或已經有人停過，所以沒有執行。請重新整理頁面，看現在的狀態再決定。',
  server_restarted: '伺服器在執行之前重新啟動了。指令只給送出當時的那一次，所以沒有執行。',
  expired: '伺服器沒有在 1 分鐘內開始執行，指令已經作廢，確定沒有執行。',
  left_over: '這個指令是在伺服器啟動之前留下的，沒有說明要留到啟動後執行，所以沒有執行。請重新做一次。',
  unattributed: '隔離區仍有歸屬不明的檔案，未刪除。請由營運核對，詳見伺服器紀錄。',
  not_checked: '但伺服器的版本比後台舊，沒有核對是不是你看到的那個角色。請到玩家頁確認，並更新伺服器。',
  not_understood: '伺服器看不懂這個指令的條件（版本比後台舊），所以沒有執行。',
  not_started: '伺服器尚未開始，請查看伺服器日誌，排除問題後再送一次。',
  not_there: '找不到這個指令：沒有在排隊，伺服器也沒有取走的紀錄。請先確認現在的狀態。',
  too_late: '來不及取消：伺服器已經取走這個指令。', cancel_failed: '取消失敗：指令檔移不掉。指令可能還在排隊。',
  maybe_half: '伺服器在途中遇到問題，可能只做了一半。請先看玩家現在的狀態，再執行一次。',
  op_in_progress: '同一個動作還在等伺服器處理，請等它結束。',
  turn_in_progress: '這位玩家還有進行中的回合，請稍後再試。', server_busy: '伺服器正在處理別的變更，不確定有沒有做。',
  no_character: '這位玩家還沒有角色。', invalid_destination: '伺服器說沒有這個區域。', no_such_player: '伺服器說沒有這位玩家。',
  delete_incomplete: '刪除未完成。請確認伺服器有沒有列為待辦；若沒有，請排除問題後再送一次。',
  reset_incomplete: '重置未完成。請確認伺服器有沒有列為待辦；若沒有，請排除問題後再送一次。',
  interrupted: '伺服器在執行途中停止，不知道做到哪裡。請先確認玩家現在的狀態，再決定要不要重做。',
  answer_unreadable: '伺服器的回覆讀不懂，不知道有沒有做。',
  network: '連不到後台。', refused: '後台拒絕了這個請求。', other: '伺服器回報錯誤，不確定有沒有做。原因請看伺服器日誌。',
};

export const errorText = (code) => ERROR[code] || code || ERROR.other;
