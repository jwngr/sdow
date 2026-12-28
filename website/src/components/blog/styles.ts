import styled from 'styled-components';

export const BlogWrapper = styled.div`
  max-width: 740px;
  padding: 4px 20px;
  margin: 20px auto;
  background-color: ${({theme}) => theme.colors.creme};
  border: solid 3px ${({theme}) => theme.colors.darkGreen};

  @media (max-width: 600px) {
    padding: 2px 16px;
    margin-bottom: 0;
    border: none;
    border-top: solid 3px ${({theme}) => theme.colors.darkGreen};
  }
`;

export const BlogDivider = styled.div`
  border-top: solid 1px ${({theme}) => theme.colors.darkGreen};
  margin: 20px auto;

  &::after {
    content: '';
  }
`;
