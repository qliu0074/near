import {read} from './api';
import type {Message} from './types';

export async function readHistory(companionId: string, pages: number) {
  const batches: Message[][] = [];
  let before = '';
  let hasOlder = true;
  for (let page = 0; page < pages && hasOlder; page++) {
    // Reuse each fresh page by its exact cursor until a write or sync invalidates it.
    const batch = await read<Message[]>(`/companions/${companionId}/messages${before}`);
    batches.push(batch);
    hasOlder = batch.length === 50;
    if (hasOlder) {
      const first = batch[0];
      before = `?before=${first.created}&before_id=${encodeURIComponent(first.id)}`;
    }
  }
  return {messages: batches.reverse().flat(), hasOlder};
}
