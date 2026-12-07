/** Which files PartTrail takes, checked in the browser before uploading (the server checks again). */

export const ACCEPT = "image/jpeg,image/png,image/webp,image/tiff,application/pdf,.xlsx,.csv";
export const MAX_BYTES = 15 * 1024 * 1024;
export const MAX_FILES = 20;

/** Why a file can't be sent, before sending it; null when it can. */
export function fileProblem(file: File): string | null {
  if (file.size === 0) return "This file is empty.";
  if (file.size > MAX_BYTES) return "Files can be up to 15 MB.";
  return null;
}
