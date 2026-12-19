/* Every app on the Apps page: its group (with the group's colour) and, per app: id, short tag, name, what it does, icon.
   Shared by the page (Home's tiles, the ask bar's app search) and apps.js (the app screens). */
"use strict";
const CATALOG = [
  ["Security", "--sec", [["security", "SEC", "Security lab", "Scan your own network, test your own apps", "terminal"],
                         ["strix", "STX", "Strix", "AI agents that test your code and apps", "bug"],
                         ["defense", "DEF", "Defense", "Who is knocking on this PC, and from where", "shield"]]],
  ["Make", "--make", [["workshop", "WSH", "Workshop", "Furniture: drawing, cut list, hardware, 3D", "hammer"],
                      ["pictures", "PIC", "Pictures", "Make pictures on your graphics card", "image"],
                      ["upscayl", "UPS", "Upscale", "Make pictures bigger and sharper", "zoom-in"],
                      ["video", "VID", "Video", "Cut, join, subtitle, download", "clapperboard"],
                      ["3d", "3D", "3D models", "Blender and FreeCAD", "box"],
                      ["openscad", "SCD", "OpenSCAD", "Measured parts as code", "drafting-compass"],
                      ["sketch", "SKT", "Sketches", "Excalidraw whiteboard", "pen-tool"],
                      ["motion", "MOT", "Motion", "Animated video from HTML + GSAP", "sparkles"]]],
  ["People", "--people", [["mail", "MAI", "Mail", "Read, write and sort email", "mail"],
                          ["messages", "MSG", "WhatsApp and calls", "Message or ring a number", "message-circle"],
                          ["phone", "TEL", "Phone line", "JARVIS makes and answers calls himself", "phone"],
                          ["contacts", "CON", "Contacts", "Names, emails and numbers", "contact"]]],
  ["Media", "--media", [["obs", "OBS", "OBS Studio", "Record, stream, scenes", "video"],
                        ["music", "MUS", "Music", "Pear Desktop: play, skip, search", "music"],
                        ["audiobooks", "ABK", "Audiobooks", "Ebooks into audiobooks", "book-audio"]]],
  ["Work", "--work", [["store", "STO", "Store", "Sums, materials, offers", "calculator"],
                      ["documents", "DOC", "Documents", "Search everything you wrote", "file-text"],
                      ["files", "FIL", "Files", "Browse and open", "folder-open"],
                      ["sync", "SYN", "Sync", "Cloud drives and Syncthing", "cloud"]]],
  ["Business", "--biz", [["shop", "SHP", "Shop dashboard", "Sales, stock and money at a glance", "shopping-bag"],
                         ["business", "BIZ", "Business apps", "ERP, CRM, accounts, inbox, marketing", "briefcase"]]],
  ["Day", "--day", [["eye", "EYE", "Jarvis Eye", "Live globe: flights, ships, cameras, history", "eye"],
                    ["weather", "WEA", "Weather", "Forecast and briefing", "cloud-sun"],
                    ["reminders", "REM", "Reminders", "Reminders and timers", "bell"]]],
  ["This PC", "--pc", [["programs", "PRG", "Programs", "Start programs, switch windows", "app-window"],
                       ["usage", "SPD", "Speed and cost", "How fast it answers, what Claude costs", "gauge"],
                       ["tools", "ALL", "Every tool", "All of JARVIS's actions, plug-ins too", "wrench"],
                       ["runs", "RUN", "Runs", "Everything you ran from here", "list-checks"]]],
];
/* id -> {id, tag, name, sub, icon, group, color} */
const APP = Object.fromEntries(CATALOG.flatMap(([group, color, items]) =>
  items.map(([id, tag, name, sub, ic]) => [id, { id, tag, name, sub, icon: ic, group, color }])));
/* The app's icon in its group's colour (an element with class ic). */
function appIcon(id, cls) {
  const a = APP[id] || { icon: "square", color: "--pc" };
  const box = document.createElement("span");
  box.className = "ic" + (cls ? " " + cls : "");
  box.style.setProperty("--c", `var(${a.color})`);
  box.appendChild(icon(a.icon));
  return box;
}
