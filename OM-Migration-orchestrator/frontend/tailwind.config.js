/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx,ts,tsx}'],
  theme: {
    extend: {
      colors: {
        brand: {
          50: '#fdf6ef',
          100: '#fbe9d6',
          200: '#f6d0ac',
          300: '#efae78',
          400: '#e58843',
          500: '#d36a23',
          600: '#b5542f',
          700: '#8f3f21',
          800: '#6b2e18',
          900: '#4a1f10',
        },
        ink: {
          50: '#f7f4ef',
          100: '#ece7dd',
          200: '#d6cdbc',
          300: '#a99a82',
          500: '#705746',
          700: '#3a2e23',
          900: '#221a13',
        },
      },
      fontFamily: {
        sans: ['"Segoe UI"', 'system-ui', 'sans-serif'],
        mono: ['Consolas', 'Monaco', 'monospace'],
      },
    },
  },
  plugins: [],
};
