export function esc(value: unknown): string {
  return String(value).replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch] || ch));
}

export const ico = (p: string): string => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${p}</svg>`;

export const icons = {
  general: ico('<circle cx="12" cy="12" r="3"/><path d="M12 2v3m0 14v3M2 12h3m14 0h3M5 5l2 2m10 10 2 2M19 5l-2 2M7 17l-2 2"/>'),
  account: ico('<circle cx="12" cy="8" r="4"/><path d="M4 21c1-5 15-5 16 0"/>'),
  update: ico('<path d="M20 7v5h-5M4 17v-5h5"/><path d="M6 7a7 7 0 0 1 12-1l2 2M4 16l2 2a7 7 0 0 0 12-1"/>'),
  storage: ico('<ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6"/>'),
  folder: ico('<path d="M3 6h7l2 2h9v11H3z"/>'),
  monitor: ico('<rect x="3" y="4" width="18" height="13" rx="2"/>'),
};

export const logoSVG = `<svg viewBox="0 0 64 64"><path d="M17 48V16h7v12l12-12h9L32 31l15 17h-9L24 35v13z" fill="#f2d6a5"/><circle cx="48" cy="17" r="4" fill="#d65b3c"/></svg>`;

export const releaseText = `Moonrise 1.0.2 Release Notes\nMoonshot AI · Build 24B61 · December 18, 2026\n\nOverview\nMoonrise 1.0.2 is a stability and security update for supported Moonrise installations.\n\nSystem\n• Improves WindowServer compositor stability on external 120 Hz displays.\n• Updates MFS snapshot maintenance so reclaimable unique extents and shared extents are accounted separately.\n• Includes Moonrise shell 5.9.1 and MFS Utilities 4.2.1.\n\nStorage\nSnapshot referenced sizes may overlap. Physical snapshot usage and reclaimable capacity depend on shared extents; adding displayed snapshot sizes directly can overstate reclaimable capacity.`;
