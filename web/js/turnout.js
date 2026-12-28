// Turnout comes in with the forms. Rounded down, as in lead.js, which has the turnout of an area.
export const percent = (share) => Math.floor(share * 100 + 1e-9);
