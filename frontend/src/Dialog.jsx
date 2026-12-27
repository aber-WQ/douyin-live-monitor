import React, {useLayoutEffect, useRef} from 'react';
import {Icon} from './MonitorValues.jsx';

const dialogStack=[];

function updateDialogLayers() {
  dialogStack.forEach(({surface,overlay},index)=>{
    const active=index===dialogStack.length-1;
    overlay.style.zIndex=String(30+index);
    overlay.inert=!active;
    surface.setAttribute('aria-modal',String(active));
  });
}

export function useDialogFocus(open, onClose) {
  const element = useRef(null);
  const close = useRef(onClose);
  close.current = onClose;
  useLayoutEffect(() => {
    if (!open || !element.current) return;
    const surface=element.current;
    const previous = document.activeElement;
    const layer={surface,overlay:surface.parentElement};
    dialogStack.push(layer);
    updateDialogLayers();
    const focusable = () =>
      [
        ...surface.querySelectorAll(
          'button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), a[href], [tabindex="0"]',
        ),
      ].filter((node) => node.getClientRects().length);
    if (!surface.contains(document.activeElement))
      (surface.querySelector('[data-initial-focus]')||focusable()[0])?.focus({ preventScroll: true });
    const listener = (event) => {
      if(dialogStack.at(-1)!==layer)return;
      if (event.key === "Escape") {
        event.preventDefault();
        close.current();
      }
      if (event.key === "Tab") {
        const items = focusable();
        const first = items[0],
          last = items[items.length - 1];
        if (
          event.shiftKey &&
          (document.activeElement === first ||
            !surface.contains(document.activeElement))
        ) {
          event.preventDefault();
          last?.focus();
        } else if (
          !event.shiftKey &&
          (document.activeElement === last ||
            !surface.contains(document.activeElement))
        ) {
          event.preventDefault();
          first?.focus();
        }
      }
    };
    document.addEventListener("keydown", listener);
    return () => {
      document.removeEventListener("keydown", listener);
      const active=dialogStack.at(-1)===layer;
      dialogStack.splice(dialogStack.indexOf(layer),1);
      updateDialogLayers();
      if (active&&previous?.isConnected&&!previous.closest('[inert]')) previous.focus({ preventScroll: true });
    };
  }, [open]);
  return element;
}
export function Modal({ title, children, onClose, className = "", icon, closeText=false }) {
  const element = useDialogFocus(true, onClose);
  return (
    <div
      className="overlay"
      onMouseDown={(event) => event.target === event.currentTarget && onClose()}
    >
      <section
        ref={element}
        className={`modal ${className}`}
        role="dialog"
        aria-modal="true"
        aria-label={title}
      >
        <header>
          <h2>{icon&&<Icon name={icon}/>} {title}</h2>
          <button className="icon-button" onClick={onClose} aria-label="关闭">
            {closeText&&<span>关闭</span>}<Icon name="x-lg" />
          </button>
        </header>
        {children}
      </section>
    </div>
  );
}

