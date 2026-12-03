import { Pipe, PipeTransform } from '@angular/core';

/**
 * Renders the small amount of Markdown the agent writes (**bold**) as HTML.
 * Everything is escaped first, so reply text can never inject markup.
 */
@Pipe({ name: 'richText' })
export class RichTextPipe implements PipeTransform {
  transform(value: string | null | undefined): string {
    const escaped = (value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
    return escaped.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  }
}
