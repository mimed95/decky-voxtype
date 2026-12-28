import { buttons } from "../py_modules/catalog.json";

export interface Binding {
  controller_primary: number;
  controller_secondary: number;
}

// A, B and the D-pad also navigate the Quick Access panel.
export function usesNavigationButton(binding: Binding): boolean {
  return (
    binding.controller_primary <= 7 ||
    (binding.controller_secondary >= 0 && binding.controller_secondary <= 7)
  );
}

export function shortcutLabel(binding: Binding): string {
  const name = (id: number) => buttons.find((b) => b.data === id)?.label.split(" (")[0];
  return [name(binding.controller_primary), name(binding.controller_secondary)].filter(Boolean).join(" + ");
}

export class Shortcut {
  private held = new Map<number, Set<number>>();

  reset = () => this.held.clear();

  // Trigger on the rising edge only. The two halves of a shortcut have to
  // come from the same controller, in either order.
  pressed(index: number, button: number, down: boolean, binding: Binding): boolean {
    // Controllers can report Menu/View as Start/Select instead.
    if (button === 8) button = 36;
    if (button === 9) button = 35;
    const { controller_primary: primary, controller_secondary: secondary } = binding;
    if (button !== primary && (secondary < 0 || button !== secondary)) return false;

    const keys = this.held.get(index);
    if (!down) {
      keys?.delete(button);
      if (!keys?.size) this.held.delete(index);
      return false;
    }
    if (keys?.has(button)) return false;
    const next = keys ?? new Set<number>();
    next.add(button);
    if (!keys) this.held.set(index, next);
    return next.has(primary) && (secondary < 0 || next.has(secondary));
  }
}
