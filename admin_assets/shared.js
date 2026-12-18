"use strict";

const $ = id => document.getElementById(id);
const paths = {
  trend: "M3 3v18h18M6 14l5-5 4 4 6-8M16 5h5v5",
  grid: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  qa: "M3 5a2 2 0 012-2h10a2 2 0 012 2v7a2 2 0 01-2 2H8l-5 4z M9 17v1a1 1 0 001 1h6l5 3V10a2 2 0 00-1-2 M7 8.5h6",
  forum: "M3 5a2 2 0 012-2h14a2 2 0 012 2v11a2 2 0 01-2 2h-9l-6 4v-4a2 2 0 01-1-2z M7 8h10M7 12h6",
  user: "M8 8a4 4 0 108 0a4 4 0 10-8 0 M4 21a8 7 0 0116 0",
  users: "M5 8a4 4 0 108 0a4 4 0 10-8 0M2 20v-1a5 4 0 015-4h4a5 4 0 015 4v1M16 4a4 4 0 010 8 M18 15a5 4 0 014 4v1",
  question: "M21 12a9 9 0 11-18 0a9 9 0 1118 0 M9.3 9a2.8 2.6 0 115.4 1c-.6 1.6-2.7 1.4-2.7 3.3 M12 16.8v.1",
  answer: "M4 17a9 9 0 1110 3.7q-3 .7-6-.6l-5 1z M8.5 12l2.4 2.5 5-5",
  exit: "M11 4H5a2 2 0 00-2 2v12a2 2 0 002 2h6 M15 7l5 5-5 5 M9 12h11",
  refresh: "M20 9a8.5 8.5 0 00-15-3L3 9 M3 4v5h5 M4 15a8.5 8.5 0 0015 3l2-3 M21 20v-5h-5",
  close: "M6 6l12 12M6 18L18 6", right: "M9 5l7 7-7 7", left: "M15 5l-7 7 7 7",
  search: "M18 10.5a7.5 7.5 0 11-15 0a7.5 7.5 0 1115 0 M16 16l5 5",
  clock: "M21 12a9 9 0 11-18 0a9 9 0 1118 0 M12 7v5l3 2",
  inbox: "M3 13l4-9h10l4 9v6a1 1 0 01-1 1H4a1 1 0 01-1-1z M3 13h5l2 3h4l2-3h5",
};
function icon(name) {
  return `<svg aria-hidden="true" class="icon" viewBox="0 0 24 24"><path d="${paths[name]}"/></svg>`;
}
document.querySelectorAll("[data-icon]").forEach(el => el.outerHTML = icon(el.dataset.icon));

// Treat every title, handle, post and JSON document as untrusted plain text.
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[c]);
}
