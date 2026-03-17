import type { Config } from 'tailwindcss';

export default {
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        surface: {
          DEFAULT: '#FAFBFC',
          alt: '#F1F5F9',
          card: '#FFFFFF',
          dark: '#0F172A',
          'dark-alt': '#1E293B',
        },
        accent: {
          blue: '#2563EB',
          'blue-light': '#3B82F6',
          'blue-pale': '#EFF6FF',
          'blue-glow': 'rgba(37, 99, 235, 0.15)',
          amber: '#F59E0B',
          'amber-light': '#FBBF24',
          'amber-pale': '#FFFBEB',
          emerald: '#10B981',
        },
        content: {
          DEFAULT: '#0F172A',
          body: '#334155',
          muted: '#64748B',
          subtle: '#94A3B8',
          inverse: '#F8FAFC',
        },
        border: {
          DEFAULT: '#E2E8F0',
          strong: '#CBD5E1',
          dark: 'rgba(255,255,255,0.1)',
        },
      },
      fontFamily: {
        display: ['"Instrument Serif"', 'Georgia', 'serif'],
        heading: ['"General Sans"', '"DM Sans"', 'system-ui', 'sans-serif'],
        body: ['"DM Sans"', 'system-ui', 'sans-serif'],
        mono: ['"JetBrains Mono"', 'monospace'],
      },
      fontSize: {
        'hero': ['clamp(2.75rem, 6vw, 5rem)', { lineHeight: '1.05', letterSpacing: '-0.02em' }],
        'section': ['clamp(2rem, 4vw, 3rem)', { lineHeight: '1.15', letterSpacing: '-0.01em' }],
      },
      boxShadow: {
        'glow-blue': '0 0 24px rgba(37, 99, 235, 0.25)',
        'glow-amber': '0 0 24px rgba(245, 158, 11, 0.25)',
        'card': '0 1px 3px rgba(0,0,0,0.04), 0 4px 12px rgba(0,0,0,0.03)',
        'card-hover': '0 4px 16px rgba(0,0,0,0.08), 0 1px 4px rgba(0,0,0,0.04)',
        'elevated': '0 8px 32px rgba(0,0,0,0.08)',
      },
      borderRadius: {
        'xl': '16px',
        '2xl': '20px',
        '3xl': '24px',
      },
      animation: {
        'fade-in': 'fadeIn 0.6s ease forwards',
        'slide-up': 'slideUp 0.6s ease forwards',
        'float': 'float 6s ease-in-out infinite',
        'pulse-slow': 'pulse 3s ease-in-out infinite',
        'glow': 'glow 2s ease-in-out infinite alternate',
      },
      keyframes: {
        fadeIn: {
          from: { opacity: '0' },
          to: { opacity: '1' },
        },
        slideUp: {
          from: { opacity: '0', transform: 'translateY(24px)' },
          to: { opacity: '1', transform: 'translateY(0)' },
        },
        float: {
          '0%, 100%': { transform: 'translateY(0)' },
          '50%': { transform: 'translateY(-12px)' },
        },
        glow: {
          from: { boxShadow: '0 0 16px rgba(37, 99, 235, 0.2)' },
          to: { boxShadow: '0 0 28px rgba(37, 99, 235, 0.35)' },
        },
      },
    },
  },
  plugins: [],
} satisfies Config;
