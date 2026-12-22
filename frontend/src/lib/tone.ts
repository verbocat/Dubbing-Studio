/**
 * Display tone for a speaker or track colour.
 *
 * The server stores bright default colours (see PALETTE in backend/app/pipeline/steps_media.py).
 * On the grey UI we show a muted, harmonious version of each one instead. The stored value is never
 * changed: this only affects how it is painted. Any colour we do not know is shown as it is.
 */
const MUTED: Record<string, string> = {
  '#5b6cff': '#52709f', // blue -> steel blue
  '#10b981': '#3f7d6a', // green -> sage
  '#f5b84a': '#8c7045', // amber -> ochre
  '#ff6b81': '#a05a68', // pink -> dusty rose
  '#8a3ffc': '#7663a0', // violet -> lavender grey
  '#22d3ee': '#3f7a88', // cyan -> slate teal
  '#f97316': '#9a6244', // orange -> terracotta
  '#a3e635': '#66763f', // lime -> olive
  '#7a84a6': '#686872', // background voices -> neutral grey
}

export function tone(color: string | null | undefined): string {
  if (!color) return MUTED['#5b6cff']
  return MUTED[color.trim().toLowerCase()] ?? color
}
