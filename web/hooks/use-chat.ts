'use client';
import {useEffect, useRef, useState} from 'react';
import {request, streamChat, ChatFailure} from '../lib/api';
import type {ChatMode, Me, RunAction} from '../lib/types';

type Submission = {content: string; mode: ChatMode; request_id: string};
export type ChatDraft = {content: string; mode: ChatMode; pending?: Submission};

export function useChat(companionId: string, me: Me, run: RunAction, drafts: Map<string, ChatDraft>) {
  const [entry, setEntry] = useState<ChatDraft>(() => drafts.get(companionId) ?? {content: '', mode: 'normal'});
  const {content: draft, mode, pending} = entry;
  const setDraft = (content: string) => setEntry(previous => ({...previous, content}));
  const setMode = (mode: ChatMode) => setEntry(previous => ({...previous, mode}));
  // Switching conversations unmounts this hook. Keep the retry key with the draft.
  useEffect(() => {drafts.set(companionId, entry);}, [drafts, companionId, entry]);
  const [warning, setWarning] = useState('');
  const [streaming, setStreaming] = useState('');
  const [generating, setGenerating] = useState(false);
  const [choices, setChoices] = useState<string[]>([]);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => {controller.current?.abort();}, []);
  const send = () => run(async () => {
    if (!draft.trim()) return;
    const submission = pending?.content === draft && pending.mode === mode
      ? pending : {content: draft, mode, request_id: crypto.randomUUID()};
    setEntry({...entry, pending: submission});
    controller.current = new AbortController(); setGenerating(true); setStreaming(''); setWarning('');
    try {
      await streamChat(`/companions/${companionId}/messages`, me.csrf, submission,
        delta => setStreaming(text => text + delta), controller.current.signal, setWarning);
      setEntry({content: '', mode});
    } catch (error) {
      if (controller.current?.signal.aborted) {
        throw new ChatFailure('Generation stopped. Your draft is preserved. Check your conversation and usage before retrying; the provider may have used tokens.', false);
      }
      if (error instanceof ChatFailure && error.safeToRetry) setEntry({content: draft, mode});
      throw error;
    } finally {setStreaming(''); setGenerating(false); controller.current = null;}
  });
  const suggest = () => run(async () => {
    const result = await request<{choices: string[]}>(`/companions/${companionId}/choices`, me.csrf, {request_id: crypto.randomUUID()});
    setChoices(result.choices);
  });
  const stop = () => controller.current?.abort();
  return {warning, draft, setDraft, mode, setMode, streaming, generating, stop, choices, send, suggest};
}
