// What the things of one world are called, for the cards of what a foe left (loot.js). These are the names of the world this
// branch is deployed for. It is the only file that differs from the branch for the project itself, where all three are empty.

/** Things that are seldom found: their card says so. */
export const RARE = new Set(['舊頂針', '獨牙的獠牙', '沒有破洞的狼皮']);

/** The most money each foe leaves (its name -> how much): that much is said to be more than usual. An accent, not the amount awarded. */
export const HIGH = new Map(Object.entries({ 青野豬: 7, 夜裡的野豬: 7, 老野豬: 11, 灰狼: 19, 北狼: 21, 土蠕蟲: 40, 會走路的草: 17, 沼地狗頭人: 21, 遺跡的狗頭人: 27, 巡邏的狗頭人: 32 }));

/** How long the end of a foe takes in the scene, where it is longer than a moment (its name -> ms): what it left comes after that, all of it together. */
export const FALLS = new Map([['獨牙', 4000]]);
