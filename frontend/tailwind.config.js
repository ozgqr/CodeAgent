// FILE: frontend/tailwind.config.js
/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        ink: { 950: '#0e0d0b', 900: '#151412', 850: '#1b1a17', 800: '#22211d', 700: '#2e2c27', 600: '#3d3a33' },
        clay: { 300: '#f0b49a', 400: '#e8956f', 500: '#d97757', 600: '#c15f3f', 700: '#9c4a30' },
        sand: { 50: '#faf9f5', 100: '#f0eee6', 200: '#e3dfd2', 300: '#c9c4b5', 400: '#a8a293', 500: '#878172' },
      },
      fontFamily: {
        sans: ['"Inter"', 'system-ui', 'sans-serif'],
        serif: ['"Source Serif 4"', 'Georgia', 'serif'],
        mono: ['"JetBrains Mono"', 'ui-monospace', 'monospace'],
      },
      boxShadow: {
        glass: '0 8px 32px rgba(0,0,0,0.35), inset 0 1px 0 rgba(255,255,255,0.04)',
      },
      keyframes: {
        'fade-in': { from: { opacity: '0', transform: 'translateY(4px)' }, to: { opacity: '1', transform: 'none' } },
        pulse2: { '0%,100%': { opacity: '0.35' }, '50%': { opacity: '1' } },
      },
      animation: {
        'fade-in': 'fade-in 180ms ease-out',
        pulse2: 'pulse2 1.4s ease-in-out infinite',
      },
    },
  },
  plugins: [],
};
