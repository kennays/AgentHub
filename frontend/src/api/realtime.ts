/**
 * Shared Singleton Server-Sent Events (SSE) Bus for Real-Time Local Sync.
 *
 * Maintains a single `EventSource` connection to `/api/events/stream` across all views,
 * handles automatic reconnection catch-up notifications, and fans out typed events
 * only to subscribed feature views without triggering root-level full-tree re-renders.
 */

import { useEffect, useRef, useState } from "react";
import { hubApi } from "./client";
import type { RealtimeEventEnvelope } from "./types";

type EventListener = (ev: RealtimeEventEnvelope) => void;
type StatusListener = (connected: boolean) => void;

class RealtimeSyncBus {
  private es: EventSource | null = null;
  private listeners = new Set<EventListener>();
  private statusListeners = new Set<StatusListener>();
  private connected = false;
  private everConnected = false;
  private reconnectTimer: number | null = null;

  public isConnected(): boolean {
    return this.connected;
  }

  public subscribe(listener: EventListener): () => void {
    this.listeners.add(listener);
    this.ensureStarted();
    return () => {
      this.listeners.delete(listener);
      this.maybeTeardown();
    };
  }

  public subscribeStatus(listener: StatusListener): () => void {
    this.statusListeners.add(listener);
    listener(this.connected);
    this.ensureStarted();
    return () => {
      this.statusListeners.delete(listener);
      this.maybeTeardown();
    };
  }

  private setConnected(next: boolean): void {
    if (this.connected === next) return;
    this.connected = next;
    for (const fn of this.statusListeners) {
      fn(next);
    }
  }

  private emit(ev: RealtimeEventEnvelope): void {
    for (const fn of this.listeners) {
      try {
        fn(ev);
      } catch {
        // isolate subscriber errors
      }
    }
  }

  private ensureStarted(): void {
    if (this.es || typeof window === "undefined" || typeof EventSource === "undefined") {
      return;
    }
    this.openConnection();
  }

  private openConnection(): void {
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    try {
      const es = new EventSource(hubApi.eventsStreamUrl());
      this.es = es;

      es.onopen = () => {
        const wasReconnect = this.everConnected && !this.connected;
        this.everConnected = true;
        this.setConnected(true);
        if (wasReconnect) {
          this.emit({
            seq: 0,
            type: "reconnected",
            payload: {},
          });
        }
      };

      es.onmessage = (msg) => {
        if (!msg.data) return;
        try {
          const parsed = JSON.parse(msg.data) as RealtimeEventEnvelope;
          if (parsed && parsed.type) {
            this.setConnected(true);
            this.everConnected = true;
            this.emit(parsed);
          }
        } catch {
          // ignore malformed keepalive/frame
        }
      };

      es.onerror = () => {
        this.setConnected(false);
        if (es.readyState === EventSource.CLOSED) {
          this.es = null;
          if (this.listeners.size > 0 || this.statusListeners.size > 0) {
            this.reconnectTimer = window.setTimeout(() => this.openConnection(), 2500);
          }
        }
      };
    } catch {
      this.setConnected(false);
    }
  }

  private maybeTeardown(): void {
    if (this.listeners.size === 0 && this.statusListeners.size === 0) {
      if (this.reconnectTimer !== null) {
        window.clearTimeout(this.reconnectTimer);
        this.reconnectTimer = null;
      }
      if (this.es) {
        this.es.close();
        this.es = null;
      }
      this.connected = false;
    }
  }
}

export const realtimeBus = new RealtimeSyncBus();

export function useRealtimeEvents(handler: EventListener): void {
  const handlerRef = useRef<EventListener>(handler);
  useEffect(() => {
    handlerRef.current = handler;
  }, [handler]);

  useEffect(() => {
    return realtimeBus.subscribe((ev) => handlerRef.current(ev));
  }, []);
}

export function useRealtimeConnected(): boolean {
  const [connected, setConnected] = useState<boolean>(() => realtimeBus.isConnected());
  useEffect(() => {
    return realtimeBus.subscribeStatus(setConnected);
  }, []);
  return connected;
}
