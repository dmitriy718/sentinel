import { Link } from 'react-router-dom';
import { cn } from '@/lib/utils';
import type { ButtonHTMLAttributes, AnchorHTMLAttributes } from 'react';

type BaseProps = {
  variant?: 'primary' | 'secondary' | 'ghost' | 'dark';
  size?: 'sm' | 'md' | 'lg';
  glow?: boolean;
};

type ButtonAsButton = BaseProps & ButtonHTMLAttributes<HTMLButtonElement> & { href?: undefined };
type ButtonAsLink = BaseProps & AnchorHTMLAttributes<HTMLAnchorElement> & { href: string };
type ButtonProps = ButtonAsButton | ButtonAsLink;

const styles = {
  primary: 'bg-accent-blue text-white hover:bg-accent-blue-light shadow-glow-blue',
  secondary: 'bg-white text-content border border-border hover:border-accent-blue hover:text-accent-blue',
  ghost: 'bg-transparent text-content-body hover:text-accent-blue hover:bg-accent-blue-pale',
  dark: 'bg-surface-dark text-content-inverse hover:bg-surface-dark-alt',
};

const sizes = {
  sm: 'px-4 py-2 text-sm',
  md: 'px-6 py-3 text-base',
  lg: 'px-8 py-4 text-lg',
};

export function Button({ variant = 'primary', size = 'md', glow, className, ...props }: ButtonProps) {
  const classes = cn(
    'inline-flex items-center justify-center gap-2 font-heading font-semibold rounded-xl',
    'transition-all duration-300 cursor-pointer no-underline',
    'hover:-translate-y-0.5 active:translate-y-0',
    styles[variant],
    sizes[size],
    glow && variant === 'primary' && 'glow-blue',
    className,
  );

  if ('href' in props && props.href) {
    const { href, ...anchorProps } = props as AnchorHTMLAttributes<HTMLAnchorElement> & { href: string };
    const isInternal =
      href.startsWith('/') &&
      !href.startsWith('//') &&
      !anchorProps.download &&
      anchorProps.target !== '_blank';
    if (isInternal) {
      return <Link to={href} {...anchorProps} className={classes} />;
    }
    return <a href={href} {...anchorProps} className={classes} />;
  }
  return <button {...(props as ButtonHTMLAttributes<HTMLButtonElement>)} className={classes} />;
}
