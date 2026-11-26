// import http from 'k6/http';
// import { check, sleep } from 'k6';

// export const options = {
//   stages: [
//     { duration: '30s', target: 50 },  // Ramp up to 50 virtual users
//     { duration: '1m',  target: 50 },  // Stay at 50 virtual users
//     { duration: '30s', target: 0 },   // Ramp down
//   ],
//   thresholds: {
//     http_req_duration: ['p(95)<500'], // 95% of requests must finish under 500ms
//     http_req_failed: ['rate<0.01'],   // Error rate must be under 1%
//   },
// };

// export default function () {
//   const res = http.post('http');
//   check(res, { 'status was 200': (r) => r.status === 200 });
//   sleep(1);
// }

import http from 'k6/http';
import { check } from 'k6';

export const options = {
  thresholds: {
    http_req_duration: ['p(95)<500'],
    http_req_failed: ['rate<0.01'],
  },
};

export default function () {
  const response = http.post(
    `http://localhost:7777/tasks`,
    JSON.stringify({
      image: 'busybox:latest',
      deadline: new Date(Date.now() + 60 * 60 * 1000).toISOString(),
      max_budget: 100,
    }),
    {
      headers: {
        'Content-Type': 'application/json',
        'X-API-Key': "sub-key",
      },
    },
  );

  check(response, { 'task created': (r) => r.status === 201 });
}