/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        cream: '#FAF7F0',
        ink: '#1E2433',
        coral: '#FF6B4A',
        skyish: '#3B82F6',
        mint: '#10B981',
        butter: '#FBBF24',
        lilac: '#8B5CF6',
      },
      fontFamily: {
        display: ['"Fredoka"', '"PingFang SC"', '"Microsoft YaHei"', 'sans-serif'],
        sans: ['"Plus Jakarta Sans"', '"PingFang SC"', '"Microsoft YaHei"', 'sans-serif'],
        mono: ['"JetBrains Mono"', '"Cascadia Code"', 'monospace'],
      },
      boxShadow: {
        tactile: '3px 3px 0px #1E2433',
        'tactile-sm': '2px 2px 0px #1E2433',
        'tactile-lg': '5px 5px 0px #1E2433',
      },
      keyframes: {
        float: {
          '0%, 100%': { transform: 'translateY(0px)' },
          '50%': { transform: 'translateY(-4px)' },
        },
        wiggle: {
          '0%, 100%': { transform: 'rotate(-2deg)' },
          '50%': { transform: 'rotate(2deg)' },
        },
        pop: {
          '0%': { opacity: '0', transform: 'translateY(8px) scale(0.98)' },
          '100%': { opacity: '1', transform: 'translateY(0) scale(1)' },
        },
      },
      animation: {
        float: 'float 3s ease-in-out infinite',
        wiggle: 'wiggle 1.8s ease-in-out infinite',
        pop: 'pop 0.28s cubic-bezier(0.22, 1, 0.36, 1) forwards',
      },
    },
  },
  plugins: [],
}
