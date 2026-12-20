FROM node:22-alpine

WORKDIR /app

COPY package*.json ./
RUN npm ci

COPY . .
RUN npm run sync-assets

EXPOSE 5173

CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0"]
