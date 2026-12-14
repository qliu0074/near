'use client';
import {useCallback, useState} from 'react';
import {readHistory} from '../lib/history';
import {useResource} from './use-resource';

export function useHistory(companionId: string) {
  const [pages, setPages] = useState(1);
  const fetcher = useCallback(() => readHistory(companionId, pages), [companionId, pages]);
  const result = useResource(`history:${companionId}:${pages}`, fetcher);
  // Keep the previous page visible while the larger history is loading.
  const [previous, setPrevious] = useState(result.data);
  if (result.data && result.data !== previous) setPrevious(result.data);
  return {...result, data: result.data ?? previous, loadOlder: () => setPages(count => count + 1)};
}
