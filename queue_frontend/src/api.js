import axios from 'axios';

export const API_BASE =
  import.meta.env.VITE_API_BASE || 'https://ml-time-predict-system.onrender.com/api';

export const WS_URL =
  import.meta.env.VITE_WS_URL || 'wss://ml-time-predict-system.onrender.com/ws/queue/';

const apiClient = axios.create({
  baseURL: API_BASE,
  headers: {
    'Content-Type': 'application/json',
  },
  timeout: 60000,
});

export const api = {
  // Check backend health & status
  getHealth: async () => {
    const res = await apiClient.get('/');
    return res.data;
  },

  // Get live queue stats, waiting list, currently serving, and recent drift logs
  getQueueStatus: async () => {
    const res = await apiClient.get('/queue/status/');
    return res.data;
  },

  // Issue a new ticket for a student
  issueTicket: async (serviceCode = 'ACC') => {
    const res = await apiClient.post('/tickets/issue/', {
      service_code: serviceCode,
    });
    return res.data;
  },

  // Call the next waiting ticket to a specific counter
  callNextTicket: async (counterId = 1) => {
    const res = await apiClient.post(`/tickets/call/${counterId}/`);
    return res.data;
  },

  // Mark active ticket(s) at a counter as completed
  completeCounterTicket: async (counterId = 1) => {
    const res = await apiClient.post(`/counters/${counterId}/complete/`);
    return res.data;
  },

  // Manual wait time prediction query
  predictWaitTime: async (params) => {
    const res = await apiClient.post('/predict/', params);
    return res.data;
  },
};

export default api;
