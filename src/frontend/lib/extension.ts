export interface SyncLimits { threads: number; messages: number }

export interface SyncResult {
  limits?: SyncLimits;
  lastFailure?: string;
  running?: boolean;
  importId?: string;
  dailyEnabled?: boolean;
  lastImport?: {importId?: string; at: number; processed?: number; saved?: number; failed?: number; lastFailure?: string; error?: string};
  saved?: number;
  processed?: number;
  error?: string;
  synced: number;
  failed: number;
  skipped?: number;
  conversations?: number;
  total?: number;
  duplicates?: number;
}

interface ExtensionRuntime {
  lastError?: { message: string };
  sendMessage(id: string, request: {type: string; limits?: SyncLimits},
    callback: (result?: SyncResult & {error?: string}) => void): void;
}

export async function triggerSync(type = 'TRIGGER_SYNC', limits?: SyncLimits): Promise<SyncResult> {
  const runtime = (window as Window & {chrome?: {runtime?: ExtensionRuntime}}).chrome?.runtime;
  if (!runtime?.sendMessage) throw new Error('DealFlow Chrome eklentisini yükleyin veya yenileyin.');
  const id = process.env.NEXT_PUBLIC_DEALFLOW_EXTENSION_ID || 'ejkkpikgifckdfnmeffgofminkjoagim';
  return new Promise((resolve, reject) => {
    runtime.sendMessage(id, {type, limits}, result => {
      const error = runtime.lastError?.message || result?.error;
      if (error || !result) reject(new Error(error || 'Eklentiden yanıt alınamadı.'));
      else resolve(result);
    });
  });
}

export function openConversationUrl(url: string): void {
  const target = new URL(url);
  if (target.protocol !== 'https:' || !['www.linkedin.com', 'linkedin.com'].includes(target.hostname)) {
    throw new Error('Invalid LinkedIn URL');
  }
  window.open(target.href, '_blank', 'noopener,noreferrer');
}
